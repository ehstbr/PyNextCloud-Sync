"""The file-oriented review window. No file operations are performed by the UI."""
from __future__ import annotations

import mimetypes
import posixpath
from typing import Callable

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gio, GLib, GObject, Gtk, Pango

from pynextcloud_sync import APP_NAME
from pynextcloud_sync.core.safety import SafetyAlert
from pynextcloud_sync.core.safety_review import ReviewAction, ReviewSession
from pynextcloud_sync.util.i18n import _, ngettext


def _h(*children, spacing=8):
    box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=spacing)
    for child in children:
        box.append(child)
    return box


def _v(*children, spacing=8):
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=spacing)
    for child in children:
        box.append(child)
    return box


def _margin(widget, value):
    widget.set_margin_top(value)
    widget.set_margin_bottom(value)
    widget.set_margin_start(value)
    widget.set_margin_end(value)
    return widget


def _label(value="", *, classes=(), expand=False, wrap=False, ellipsize=False):
    widget = Gtk.Label(label=value, xalign=0, hexpand=expand, wrap=wrap)
    if wrap:
        widget.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
    if ellipsize:
        widget.set_ellipsize(Pango.EllipsizeMode.END)
        widget.set_single_line_mode(True)
    widget.set_css_classes(list(classes))
    return widget


def _icon(name, size=16):
    return Gtk.Image(icon_name="pynextcloud-sync-" + name, pixel_size=size)


def _fixed(widget, width):
    widget.set_size_request(width, -1)
    return widget


def _scroll(content):
    return Gtk.ScrolledWindow(
        child=content, vexpand=True, hexpand=True,
        hscrollbar_policy=Gtk.PolicyType.NEVER,
    )


def _file_icon(path):
    mime = mimetypes.guess_type(path)[0] or ""
    if mime.startswith("image/"):
        return "review-image-x-generic"
    if mime.startswith("video/"):
        return "review-video-x-generic"
    if mime.startswith("audio/"):
        return "review-audio-x-generic"
    if mime == "application/pdf" or mime.endswith("wordprocessingml.document") or mime == "application/msword":
        return "review-x-office-document"
    if ("spreadsheet" in mime or mime in ("application/vnd.ms-excel", "text/csv")):
        return "review-x-office-spreadsheet"
    if mime.startswith("text/") or path.lower().endswith((".md", ".txt", ".log")):
        return "review-text-x-generic"
    return "review-application-x-generic"


_ACTION_ICONS = {
    ReviewAction.DELETE: "user-trash-symbolic",
    ReviewAction.RESTORE: "document-save-symbolic",
    ReviewAction.PENDING: "dialog-question-symbolic",
}
_ACTION_CLASSES = {
    ReviewAction.DELETE: "review-delete",
    ReviewAction.RESTORE: "review-restore",
    ReviewAction.PENDING: "review-pending",
}


def _action_title(action):
    return {
        ReviewAction.DELETE: _("Approve Deletion"),
        ReviewAction.RESTORE: _("Restore from Nextcloud"),
        ReviewAction.PENDING: _("Pending"),
    }[action]


def _action_description(action):
    return {
        ReviewAction.DELETE: _("Allow deletion from Nextcloud once."),
        ReviewAction.RESTORE: _("Download the file from Nextcloud to this computer."),
        ReviewAction.PENDING: _("Decide what to do later."),
    }[action]


class _FileItem(GObject.Object):
    action = GObject.Property(type=str, default=ReviewAction.DELETE.value)
    checked = GObject.Property(type=bool, default=False)

    def __init__(self, path, folder, display_folder):
        super().__init__()
        self.path = path
        self.name = posixpath.basename(path)
        self.folder = folder
        self.display_folder = display_folder
        self.icon_name = _file_icon(path)


class _FolderItem(GObject.Object):
    summary = GObject.Property(type=str, default="")

    def __init__(self, path, display, count):
        super().__init__()
        self.path, self.display, self.count = path, display, count


class SafetyReviewWindow(Adw.ApplicationWindow):
    WIDTH = 1140
    HEIGHT = 800
    DETAILS_WIDTH = 395
    SIDEBAR_WIDTH = 228
    ACTION_WIDTH = 232
    FOLDER_WIDTH = 125
    WINDOW_MARGIN = 32
    PANEL_GAP = 14
    # A small monitor should never force the details over the file rows.
    THREE_COLUMN_MIN = 1200
    TWO_COLUMN_MIN = 900

    def __init__(
        self, application, alert: SafetyAlert, *, parent: Gtk.Window | None,
        on_apply: Callable, on_close: Callable,
    ):
        super().__init__(application=application, title=_("Review Deletions"))
        self.alert = alert
        self.session = ReviewSession(alert)
        self._on_apply, self._on_close = on_apply, on_close
        self._busy = False
        self._disposed = False
        self._timer = 0
        self._details_open = False
        self._compact_paths = False
        self._compact_details_height = False
        self._expanded_for_details = False
        self._surface_layout_handler = 0
        self._layout_surface = None
        self._previous_size = (self.WIDTH, self.HEIGHT)
        self._folder = None
        self._query = ""
        self._pending_only = False
        self._updating_checks = False
        self._detail_source = 0
        self._bound_rows = set()
        self.set_default_size(self.WIDTH, self.HEIGHT)
        self.set_resizable(True)
        self.set_modal(True)
        if parent:
            self.set_transient_for(parent)
        self.connect("map", self._mapped)
        self.connect("unmap", self._unmapped)
        self.connect("close-request", self._close_requested)
        self._install_style()
        self._create_models()
        self._build()

    def _install_style(self):
        self._style = Gtk.CssProvider()
        self._style.load_from_data(b"""
            .review-banner, .review-card { background: @card_bg_color; border-radius: 11px; }
            .review-banner { padding: 15px 17px; }
            .review-card { border: 1px solid alpha(@window_fg_color,.10); }
            .review-sidebar, .review-details { padding: 12px; }
            .review-details { background: mix(@window_bg_color, @window_fg_color, .06); border: 1px solid alpha(@window_fg_color,.12); border-radius: 11px; padding: 15px; }
            .review-header { background: alpha(@window_fg_color,.045); padding: 5px 12px;
                border-bottom: 1px solid alpha(@window_fg_color,.10); }
            .review-file { padding: 3px 12px; min-height: 37px; }
            .review-files, .review-folders { background: transparent; }
            .review-files row { padding: 0; border-bottom: 1px solid alpha(@window_fg_color,.08); }
            .review-files row:selected { background: alpha(@accent_color,.19); }
            .review-file.review-checked { background: alpha(@accent_color,.08); }
            .review-file menubutton button { min-height: 24px; padding: 3px 9px; }
            .review-folders row { padding: 0; border-radius: 7px; }
            .review-folders row:selected { background: alpha(@accent_color,.20); }
            .review-delete { color: @error_color; }
            .review-restore { color: @success_color; }
            .review-pending { color: @warning_color; }
            .review-status { border-radius: 20px; padding: 6px 10px; background: alpha(@warning_color,.13); color: @warning_color; }
            .review-summary { font-weight: 600; }
            .review-detail-choice { padding: 8px; border-radius: 7px; background: alpha(@window_fg_color,.04); }
            .review-details.review-detail-compact { padding: 12px; }
            .review-detail-compact .review-detail-choice { padding: 5px; }
            .review-apply { min-height: 34px; }
            .review-apply:disabled { background-color: alpha(@window_fg_color,.10); color: alpha(@window_fg_color,.54); }
            .review-popover-choice { padding: 7px; }
            .review-footer { border-top: 1px solid alpha(@window_fg_color,.12); padding: 13px 20px 15px; }
        """)
        Gtk.StyleContext.add_provider_for_display(
            self.get_display(), self._style, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
        )

    def _create_models(self):
        parents = [posixpath.dirname(path) for path in self.alert.missing_paths]
        self._common = posixpath.commonpath(parents) if parents else ""
        self._files = Gio.ListStore.new(_FileItem)
        self._by_path = {}
        self._by_folder = {}
        for path in sorted(self.alert.missing_paths, key=str.casefold):
            parent = posixpath.dirname(path)
            short = posixpath.relpath(parent or ".", self._common or ".")
            display = _("This Folder") if short == "." else short
            item = _FileItem(path, parent, display)
            self._files.append(item)
            self._by_path[path] = item
            self._by_folder.setdefault(parent, set()).add(path)
        self._folders = Gio.ListStore.new(_FolderItem)
        self._folder_items = [_FolderItem(None, _("All Files"), len(self._by_path))]
        for folder in sorted(self._by_folder, key=str.casefold):
            short = posixpath.relpath(folder or ".", self._common or ".")
            display = _("This Folder") if short == "." else short
            self._folder_items.append(_FolderItem(folder, display, len(self._by_folder[folder])))
        self._folders.splice(0, 0, self._folder_items)
        self._filter = Gtk.CustomFilter.new(self._matches)
        self._visible = Gtk.FilterListModel(model=self._files, filter=self._filter)
        self._file_selection = Gtk.SingleSelection(
            model=self._visible, autoselect=True, can_unselect=True,
        )
        self._folder_selection = Gtk.SingleSelection(model=self._folders, autoselect=True)

    def _matches(self, item):
        return ((self._folder is None or item.folder == self._folder)
                and (not self._query or self._query in item.path.casefold())
                and (not self._pending_only or item.action == ReviewAction.PENDING.value))

    def _build(self):
        page = _v(spacing=0)
        header = Adw.HeaderBar()
        header.set_title_widget(Adw.WindowTitle(title=_("Review Deletions"), subtitle=APP_NAME))
        header.set_show_start_title_buttons(False)
        header.pack_start(_icon("security-high-symbolic", 18))
        page.append(header)

        body = _margin(_v(spacing=12), 18)
        body.set_vexpand(True)
        total = len(self._by_path)
        banner_text = _v(
            _label(ngettext("{count} local deletion awaits confirmation",
                           "{count} local deletions await confirmation", total).format(count=total),
                   classes=("title-3",), wrap=True),
            _label(_("Deletion is the proposed action. Review the files before applying the changes to Nextcloud."),
                   classes=("dim-label", "caption"), wrap=True),
            spacing=4,
        )
        banner_text.set_hexpand(True)
        status = _h(_icon("media-playback-pause-symbolic", 14), _label(_("Synchronization Paused")), spacing=6)
        status.add_css_class("review-status")
        status.set_valign(Gtk.Align.CENTER)
        shield = _icon("security-high-symbolic", 38)
        shield.add_css_class("review-pending")
        banner = _h(shield, banner_text, status, spacing=14)
        banner.add_css_class("review-banner")
        body.append(banner)
        self._error = _label("", classes=("error",), wrap=True)
        self._error.set_visible(False)
        body.append(self._error)

        self._outer = _h(spacing=self.PANEL_GAP)
        self._outer.set_vexpand(True)
        self._outer.set_valign(Gtk.Align.FILL)
        # Docked siblings are measured together; no translucent overlay or
        # hidden row controls can end up beneath the details panel.
        self._workspace = self._outer
        body.append(self._workspace)
        self._sidebar = _fixed(_v(_label(_("Locations"), classes=("heading",)), spacing=8), self.SIDEBAR_WIDTH)
        self._sidebar.set_hexpand(False)
        self._sidebar.add_css_class("review-card")
        self._sidebar.add_css_class("review-sidebar")
        folder_factory = Gtk.SignalListItemFactory()
        folder_factory.connect("setup", self._folder_setup)
        folder_factory.connect("bind", self._folder_bind)
        folder_factory.connect("unbind", self._folder_unbind)
        folders = Gtk.ListView(model=self._folder_selection, factory=folder_factory)
        folders.add_css_class("review-folders")
        folder_scroll = _scroll(folders)
        folder_scroll.set_hexpand(False)
        self._sidebar.append(folder_scroll)
        groups = len(self._by_folder)
        self._sidebar.append(_label(
            ngettext("{count} affected folder", "{count} affected folders", groups).format(count=groups),
            classes=("dim-label", "caption"),
        ))
        self._outer.append(self._sidebar)

        self._center = _v(spacing=9)
        self._center.set_hexpand(True)
        self._outer.append(self._center)
        self._crumb = _label(classes=("dim-label", "caption"), ellipsize=True, expand=True)
        self._title = _label(_("All Files"), classes=("title-3",), ellipsize=True, expand=True)
        self._folder_count = _label(classes=("dim-label", "caption"))
        headings = _v(self._crumb, _h(self._title, self._folder_count))
        headings.set_hexpand(True)
        self._show_details = Gtk.Button(
            child=_h(_icon("go-previous-symbolic"), _label(_("Details")), spacing=6),
            tooltip_text=_("Open file details"),
        )
        self._show_details.connect("clicked", lambda *_: self._toggle_details(True))
        self._center.append(_h(headings, self._show_details, spacing=14))
        # On compact displays the folder selector takes the place of the
        # full sidebar while the details are open.
        self._compact_folders = Gtk.DropDown.new_from_strings([item.display for item in self._folder_items])
        compact_factory = Gtk.SignalListItemFactory()
        compact_factory.connect("setup", lambda _, li: li.set_child(_label(ellipsize=True, expand=True)))
        def bind_compact_folder(_, li):
            label = li.get_child()
            label.set_text(li.get_item().get_string())
            label.set_tooltip_text(label.get_text())
        compact_factory.connect("bind", bind_compact_folder)
        self._compact_folders.set_factory(compact_factory)
        self._compact_folders.set_hexpand(True)
        self._compact_folders.set_tooltip_text(_("Locations"))
        self._compact_folders.set_visible(False)
        self._compact_folders.connect("notify::selected", self._compact_folder_changed)
        self._center.append(self._compact_folders)

        self._search = Gtk.SearchEntry(placeholder_text=_("Search files"), hexpand=True)
        self._search.set_size_request(180, -1)
        self._search.connect("search-changed", self._search_changed)
        self._filter_dropdown = Gtk.DropDown.new_from_strings([_("All"), _("Pending")])
        self._filter_dropdown.connect("notify::selected", self._filter_changed)
        self._batch_all, self._batch_all_label = self._batch_button(
            _("Set action for all files"), lambda: tuple(self._by_path)
        )
        self._batch_folder, self._batch_folder_label = self._batch_button(
            _("Set action for this folder"), lambda: tuple(self._by_folder.get(self._folder, ()))
        )
        self._batch_selection, self._batch_selection_label = self._batch_button(
            _("Set action for the selected files"), lambda: tuple(self.session.selected)
        )
        # FlowBox wraps at smaller viewports without expanding the window.
        controls = Gtk.FlowBox(selection_mode=Gtk.SelectionMode.NONE, homogeneous=False,
                               min_children_per_line=1, max_children_per_line=5,
                               column_spacing=7, row_spacing=5)
        for w in (self._search, self._filter_dropdown, self._batch_all,
                  self._batch_folder, self._batch_selection):
            controls.insert(w, -1)
        self._folder_batch_child = self._batch_folder.get_parent()
        self._center.append(controls)

        self._table = _v(spacing=0)
        self._table.set_vexpand(True)
        self._table.set_overflow(Gtk.Overflow.HIDDEN)
        self._table.add_css_class("review-card")
        self._check_all = _fixed(Gtk.CheckButton(tooltip_text=_("Select the visible files")), 25)
        self._check_all.connect("toggled", self._select_visible)
        self._folder_heading = _fixed(_label(_("Folder")), self.FOLDER_WIDTH)
        head = _h(self._check_all, _label(_("Name"), expand=True), self._folder_heading,
                  _fixed(_label(_("Action to Apply")), self.ACTION_WIDTH))
        head.set_css_classes(["review-header", "caption", "dim-label"])
        self._table.append(head)
        factory = Gtk.SignalListItemFactory()
        factory.connect("setup", self._file_setup)
        factory.connect("bind", self._file_bind)
        factory.connect("unbind", self._file_unbind)
        self._file_view = Gtk.ListView(model=self._file_selection, factory=factory)
        self._file_view.set_single_click_activate(False)
        self._file_view.add_css_class("review-files")
        self._file_selection.connect("notify::selected-item", lambda *_: self._schedule_detail())
        self._table.append(_scroll(self._file_view))
        self._center.append(self._table)
        self._empty = _label(_("No files match the current filter."), classes=("dim-label",), wrap=True)
        self._center.append(self._empty)
        self._helper = _label(_("Select a file to inspect it. Check multiple files to set their actions together."),
                               classes=("dim-label", "caption"), wrap=True)
        self._center.append(self._helper)
        self._create_panel()
        self._details.set_visible(False)
        self._outer.append(self._details)
        page.append(body)
        page.append(self._build_footer())
        self.set_content(page)
        self._folder_selection.connect("notify::selected-item", self._folder_changed)
        self._refresh()

    def _folder_setup(self, _factory, li):
        title = _label(classes=("heading",), ellipsize=True)
        summary = _label(classes=("dim-label", "caption"), ellipsize=True)
        texts = _v(title, summary, spacing=3)
        texts.set_hexpand(True)
        ico = _icon("review-folder", 25)
        count = _label(classes=("dim-label", "caption"))
        li.set_child(_margin(_h(ico, texts, count, spacing=9), 9))
        li._parts = (ico, title, summary, count)
        li._handler = None

    def _folder_bind(self, _factory, li):
        item = li.get_item()
        ico, title, summary, count = li._parts
        ico.set_from_icon_name("pynextcloud-sync-" + ("view-list-symbolic" if item.path is None else "review-folder"))
        title.set_text(item.display)
        title.set_tooltip_text(item.path or item.display)
        count.set_text(str(item.count))
        summary.set_text(item.summary)
        li._handler = item.connect("notify::summary", lambda o, *_: summary.set_text(o.summary))

    def _folder_unbind(self, _factory, li):
        if li._handler is not None:
            li.get_item().disconnect(li._handler)
            li._handler = None

    def _file_setup(self, _factory, li):
        cb = _fixed(Gtk.CheckButton(), 25)
        icon = _icon("review-application-x-generic", 30)
        name = _label(expand=True, ellipsize=True)
        folder_caption = _label(classes=("dim-label", "caption"), ellipsize=True)
        folder_caption.set_visible(False)
        name_box = _v(name, folder_caption, spacing=2)
        name_box.set_hexpand(True)
        name_box.set_valign(Gtk.Align.CENTER)
        fbox = _h(icon, name_box, spacing=10)
        fbox.set_hexpand(True)
        folder = _fixed(_label(classes=("dim-label",), ellipsize=True), self.FOLDER_WIDTH)
        action = Gtk.MenuButton(valign=Gtk.Align.CENTER)
        _fixed(action, self.ACTION_WIDTH)
        leading = _icon("user-trash-symbolic")
        action_text = _label(expand=True, ellipsize=True)
        action.set_child(_h(leading, action_text, _icon("go-down-symbolic", 12), spacing=7))
        action.set_popover(self._action_popover(
            _("Choose the action for this file"),
            lambda choice: self._assign((li.get_item().path,), choice) if li.get_item() else None,
        ))
        row = _h(cb, fbox, folder, action, spacing=8)
        row.add_css_class("review-file")
        li.set_child(row)
        li._parts = cb, icon, name, folder, action, leading, action_text, folder_caption
        li._ids = []
        li._binding = False

        def toggled(widget):
            item = li.get_item()
            if item and not li._binding and not self._updating_checks:
                self._set_checked(item, widget.get_active())
        cb.connect("toggled", toggled)

    def _file_bind(self, _factory, li):
        self._bound_rows.add(li)
        item = li.get_item()
        cb, icon, name, folder, action, leading, action_text, folder_caption = li._parts
        li._binding = True
        cb.set_active(item.checked)
        li._binding = False
        icon.set_from_icon_name("pynextcloud-sync-" + item.icon_name)
        name.set_text(item.name)
        name.set_tooltip_text(item.path)
        folder.set_text(item.display_folder)
        folder.set_tooltip_text(item.folder)
        folder_caption.set_text(item.display_folder)
        folder_caption.set_tooltip_text(item.folder)
        self._update_row_paths(li)

        def refresh_action(obj, *_):
            choice = ReviewAction(obj.action)
            for style in _ACTION_CLASSES.values():
                action.remove_css_class(style)
            action.add_css_class(_ACTION_CLASSES[choice])
            leading.set_from_icon_name("pynextcloud-sync-" + _ACTION_ICONS[choice])
            action_text.set_text(_action_title(choice))

        def refresh_check(obj, *_):
            li._binding = True
            cb.set_active(obj.checked)
            if obj.checked:
                li.get_child().add_css_class("review-checked")
            else:
                li.get_child().remove_css_class("review-checked")
            li._binding = False

        refresh_action(item)
        refresh_check(item)
        li._ids = [item.connect("notify::action", refresh_action),
                   item.connect("notify::checked", refresh_check)]

    def _file_unbind(self, _factory, li):
        self._bound_rows.discard(li)
        for handler in li._ids:
            li.get_item().disconnect(handler)
        li._ids = []

    def _action_popover(self, title, on_choose):
        pop = Gtk.Popover()
        content = _v(_margin(_label(title, classes=("dim-label", "caption")), 6), spacing=2)
        for choice in (ReviewAction.RESTORE, ReviewAction.DELETE, ReviewAction.PENDING):
            text = _v(_label(_action_title(choice), classes=(_ACTION_CLASSES[choice], "heading")),
                      _label(_action_description(choice), classes=("dim-label", "caption"), wrap=True), spacing=3)
            text.set_hexpand(True)
            b = Gtk.Button(child=_h(_icon(_ACTION_ICONS[choice], 19), text, spacing=10),
                           css_classes=["flat", "review-popover-choice"])
            def choose(_b, choice=choice):
                pop.popdown()
                on_choose(choice)
            b.connect("clicked", choose)
            content.append(b)
        pop.set_child(_margin(content, 3))
        return pop

    def _batch_button(self, title, target):
        txt = _label(ellipsize=True)
        btn = Gtk.MenuButton(child=_h(txt, _icon("go-down-symbolic", 12), spacing=6))
        btn.set_popover(self._action_popover(title, lambda c: self._assign(target(), c)))
        return btn, txt

    def _folder_changed(self, *_):
        item = self._folder_selection.get_selected_item()
        self._folder = item.path if item else None
        self._search.set_text("")
        self._query = ""
        self._filter_dropdown.set_selected(0)
        self._pending_only = False
        self._clear_checks()
        self._filter.changed(Gtk.FilterChange.DIFFERENT)
        self._compact_folders.set_selected(self._folder_selection.get_selected())
        self._update_path_columns()
        self._refresh()
        self._schedule_detail()

    def _compact_folder_changed(self, dropdown, _param):
        selected = dropdown.get_selected()
        if selected != self._folder_selection.get_selected():
            self._folder_selection.set_selected(selected)

    def _update_row_paths(self, row):
        row._parts[3].set_visible(self._folder is None and not self._compact_paths)
        row._parts[7].set_visible(self._folder is None and self._compact_paths)

    def _update_path_columns(self):
        self._folder_heading.set_visible(self._folder is None and not self._compact_paths)
        for row in self._bound_rows:
            self._update_row_paths(row)

    def _search_changed(self, entry):
        self._query = entry.get_text().casefold()
        self._refilter()

    def _filter_changed(self, dropdown, _param):
        self._pending_only = dropdown.get_selected() == 1
        self._refilter()

    def _refilter(self):
        self._clear_checks()
        self._filter.changed(Gtk.FilterChange.DIFFERENT)
        self._refresh()
        self._schedule_detail()

    def _clear_checks(self):
        self._updating_checks = True
        for path in tuple(self.session.selected):
            self._by_path[path].checked = False
        self.session.selected.clear()
        self._updating_checks = False

    def _visible_paths(self):
        return tuple(self._visible.get_item(i).path for i in range(self._visible.get_n_items()))

    def _set_checked(self, item, selected):
        item.checked = selected
        if selected:
            self.session.selected.add(item.path)
        else:
            self.session.selected.discard(item.path)
        self._refresh_selection()

    def _select_visible(self, cb):
        if self._updating_checks:
            return
        self._updating_checks = True
        for path in self._visible_paths():
            self._by_path[path].checked = cb.get_active()
            if cb.get_active():
                self.session.selected.add(path)
            else:
                self.session.selected.discard(path)
        self._updating_checks = False
        self._refresh_selection()

    def _assign(self, paths, action):
        if self._busy:
            return
        paths = tuple(path for path in paths if path in self._by_path)
        self.session.assign(paths, action)
        for path in paths:
            self._by_path[path].action = action.value
        if self._pending_only:
            self._refilter()
        else:
            self._refresh()
        self._schedule_detail()

    def _refresh_selection(self):
        visible = set(self._visible_paths())
        selected = self.session.selected.intersection(visible)
        self._updating_checks = True
        self._check_all.set_active(bool(visible) and selected == visible)
        self._check_all.set_inconsistent(bool(selected) and selected != visible)
        self._check_all.set_sensitive(bool(visible))
        self._updating_checks = False
        self._batch_selection_label.set_text(_("Action for Selection ({count})").format(count=len(self.session.selected)))
        self._batch_selection.set_sensitive(bool(self.session.selected))

    def _refresh(self):
        all_paths = tuple(self._by_path)
        current_paths = all_paths if self._folder is None else tuple(self._by_folder.get(self._folder, ()))
        self._title.set_text(_("All Files") if self._folder is None else
                             (posixpath.basename(self._folder) or _("This Folder")))
        shown_path = self._common if self._folder is None else self._folder
        self._crumb.set_text("Nextcloud" + ("  ›  " + shown_path.replace("/", "  ›  ") if shown_path else ""))
        self._crumb.set_tooltip_text("/" + (shown_path or ""))
        pending = sum(self.session.actions[p] == ReviewAction.PENDING for p in current_paths)
        self._folder_count.set_text(
            ngettext("{count} file", "{count} files", len(current_paths)).format(count=len(current_paths))
            + " · " + self._pending_text(pending)
        )
        self._batch_all_label.set_text(_("Action for All ({count})").format(count=len(all_paths)))
        self._batch_folder_label.set_text(_("Folder ({count})").format(count=len(current_paths)))
        self._folder_batch_child.set_visible(self._folder is not None)
        # Calculate counts in one pass, independent of filters/selection.
        n_restore = n_delete = n_pending = 0
        per_folder = {}
        for path, action in self.session.actions.items():
            if action == ReviewAction.PENDING:
                n_pending += 1
                folder = self._by_path[path].folder
                per_folder[folder] = per_folder.get(folder, 0) + 1
            elif action == ReviewAction.RESTORE:
                n_restore += 1
            else:
                n_delete += 1
        for item in self._folder_items:
            count = n_pending if item.path is None else per_folder.get(item.path, 0)
            item.summary = self._pending_text(count) if count else _("Actions defined")
        self._restore_count.set_text(_("{count} to restore").format(count=n_restore))
        self._delete_count.set_text(ngettext("{count} deletion on Nextcloud", "{count} deletions on Nextcloud", n_delete).format(count=n_delete))
        self._pending_count.set_text(self._pending_text(n_pending))
        self._total_count.set_text(_("{defined} of {total} with an action").format(defined=len(all_paths)-n_pending,total=len(all_paths)))
        self._empty.set_visible(self._visible.get_n_items() == 0)
        self._refresh_selection()
        self._refresh_apply()

    @staticmethod
    def _pending_text(count):
        return _("1 pending item") if count == 1 else _("{count} pending").format(count=count)

    def _create_panel(self):
        self._details = _fixed(_v(spacing=10), self.DETAILS_WIDTH)
        self._details.set_hexpand(False)
        self._details.set_vexpand(True)
        self._details.add_css_class("review-details")
        self._hide_details = Gtk.Button(icon_name="pynextcloud-sync-go-next-symbolic",
                                        tooltip_text=_("Collapse file details"))
        self._hide_details.connect("clicked", lambda *_: self._toggle_details(False))
        self._details.append(_h(_label(_("File Details"), classes=("heading",), expand=True),
                                self._hide_details))
        self._detail_box = _v(spacing=10)
        self._details.append(_scroll(self._detail_box))

    def _schedule_detail(self):
        if self._details_open and not self._detail_source and not self._disposed:
            self._detail_source = GLib.idle_add(self._rebuild_detail)

    def _rebuild_detail(self):
        self._detail_source = 0
        if self._disposed or not self._details_open:
            return GLib.SOURCE_REMOVE
        while child := self._detail_box.get_first_child():
            self._detail_box.remove(child)
        item = self._file_selection.get_selected_item()
        if not item:
            self._detail_box.append(_label(_("Select a file to view its details."), classes=("dim-label",), wrap=True))
            return GLib.SOURCE_REMOVE
        self._details_file_icon = _icon(item.icon_name, 36 if self._compact_details_height else 48)
        self._detail_box.append(_h(self._details_file_icon, _label(item.name, classes=("heading",), wrap=True, expand=True), spacing=11))
        path = _label("/" + (item.folder + "/" if item.folder else ""), classes=("dim-label", "caption"), wrap=True)
        path.set_selectable(True)
        self._detail_box.append(_v(_label(_("Location"), classes=("dim-label", "caption")), path, spacing=4))
        states = _v(
            _h(_icon("computer-symbolic"), _label(_("Local Folder"), expand=True), _label(_("Missing"), classes=("review-pending",))),
            _h(_icon("network-server-symbolic"), _label("Nextcloud", expand=True), _label(_("Not Verified"), classes=("dim-label",))),
            spacing=6 if self._compact_details_height else 9,
        )
        states.add_css_class("review-detail-choice")
        self._detail_box.append(states)
        self._detail_box.append(Gtk.Separator())
        self._detail_box.append(_label(_("What should happen to this file?"), classes=("heading",)))
        first = None
        for choice in (ReviewAction.RESTORE, ReviewAction.DELETE, ReviewAction.PENDING):
            cb = Gtk.CheckButton()
            if first is None:
                first = cb
            else:
                cb.set_group(first)
            cb.set_active(item.action == choice.value)
            text = _v(_label(_action_title(choice), classes=("heading", _ACTION_CLASSES[choice]), wrap=True),
                      _label(_action_description(choice), classes=("dim-label", "caption"), wrap=True), spacing=3)
            text.set_hexpand(True)
            cb.set_child(_h(_icon(_ACTION_ICONS[choice]), text))
            cb.set_hexpand(True)
            cb.add_css_class("review-detail-choice")
            cb.connect("toggled", lambda b, c=choice, p=item.path:
                       self._assign((p,), c) if b.get_active() and self.session.actions[p] != c else None)
            self._detail_box.append(cb)
        return GLib.SOURCE_REMOVE

    def _monitor_width(self):
        surface = self.get_surface()
        monitor = self.get_display().get_monitor_at_surface(surface) if surface else None
        return monitor.get_geometry().width if monitor else self.WIDTH

    def _configure_details_layout(self, width, height=None):
        """Choose measured, non-overlapping columns for the allocated width.

        Keep three panes on desktops, two with a folder selector on compact
        screens, and only the file detail on very narrow windows. No overlay
        is used. The list model, selection, scroll controls and countdown
        remain alive even when a pane is temporarily hidden.
        """
        compact_height = (height if height is not None else self.get_height()) < 750
        self._compact_details_height = compact_height
        if compact_height:
            self._details.add_css_class("review-detail-compact")
        else:
            self._details.remove_css_class("review-detail-compact")
        self._details.set_spacing(6 if compact_height else 10)
        self._detail_box.set_spacing(6 if compact_height else 10)
        if hasattr(self, "_details_file_icon"):
            self._details_file_icon.set_pixel_size(36 if compact_height else 48)
        show_sidebar = not self._details_open or width >= self.THREE_COLUMN_MIN
        show_list = not self._details_open or width >= self.TWO_COLUMN_MIN
        if not self._details_open:
            panel_width = self.DETAILS_WIDTH
            compact_paths = False
        elif not show_list:
            panel_width = 280
            compact_paths = True
        elif show_sidebar:
            # Reserve a readable list first, then use the remaining width
            # for details (up to the regular panel width).
            panel_width = min(self.DETAILS_WIDTH, max(
                320, width - 36 - self.PANEL_GAP * 2 - self.SIDEBAR_WIDTH - 690
            ))
            compact_paths = width - 36 - self.PANEL_GAP * 2 - self.SIDEBAR_WIDTH - panel_width < 780
        else:
            panel_width = min(350, max(300, width - 36 - self.PANEL_GAP - 520))
            compact_paths = True
        self._sidebar.set_visible(show_sidebar)
        self._center.set_visible(show_list)
        self._compact_folders.set_visible(show_list and not show_sidebar)
        self._details.set_hexpand(not show_list)
        self._details.set_size_request(panel_width, -1)
        if self._compact_paths != compact_paths:
            self._compact_paths = compact_paths
            self._update_path_columns()

    def _surface_layout(self, _surface, width, height):
        if self._details_open and not self._disposed:
            self._configure_details_layout(width, height)

    def _toggle_details(self, open_panel):
        if self._details_open == open_panel or self._busy:
            return
        self._details_open = open_panel
        self._show_details.set_visible(not open_panel)
        if open_panel:
            surface = self.get_surface()
            self._previous_size = (surface.get_width(), surface.get_height()) if surface else self.get_default_size()
            available = max(650, self._monitor_width() - self.WINDOW_MARGIN)
            target = self._previous_size[0] if self.is_maximized() else min(
                available, self._previous_size[0] + self.DETAILS_WIDTH + self.PANEL_GAP
            )
            self._expanded_for_details = not self.is_maximized() and target != self._previous_size[0]
            self._configure_details_layout(target, self._previous_size[1])
            self._details.set_visible(True)
            if self._expanded_for_details:
                self.set_default_size(target, self._previous_size[1])
            self._rebuild_detail()
        else:
            self._details.set_visible(False)
            self._configure_details_layout(self._previous_size[0])
            if self._expanded_for_details and not self.is_maximized():
                self.set_default_size(
                    min(self._previous_size[0], max(650, self._monitor_width() - self.WINDOW_MARGIN)),
                    self._previous_size[1],
                )
            self._expanded_for_details = False

    def _build_footer(self):
        footer = _v(spacing=10)
        footer.add_css_class("review-footer")
        self._restore_count = _label(classes=("review-summary", "review-restore"))
        self._delete_count = _label(classes=("review-summary", "review-delete"))
        self._pending_count = _label(classes=("review-summary", "review-pending"))
        self._total_count = _label(classes=("dim-label", "caption"))
        summary = _h(spacing=13)
        for index, (choice, lbl) in enumerate([
            (ReviewAction.RESTORE, self._restore_count), (ReviewAction.DELETE, self._delete_count),
            (ReviewAction.PENDING, self._pending_count),
        ]):
            if index:
                summary.append(Gtk.Separator(orientation=Gtk.Orientation.VERTICAL))
            img = _icon(_ACTION_ICONS[choice])
            img.add_css_class(_ACTION_CLASSES[choice])
            summary.append(_h(img, lbl, spacing=6))
        self._total_count.set_hexpand(True)
        self._total_count.set_xalign(1.0)
        self._total_count.set_ellipsize(Pango.EllipsizeMode.END)
        summary.append(self._total_count)
        footer.append(summary)
        self._keep = Gtk.Button(label=_("Keep Paused"))
        self._keep.connect("clicked", lambda *_: self.close())
        self._apply_label = Gtk.Label(label=_("Apply Decisions"), xalign=0.5, halign=Gtk.Align.CENTER)
        self._apply = Gtk.Button(child=self._apply_label, css_classes=["suggested-action", "review-apply"])
        self._apply.set_size_request(224, -1)
        self._apply.set_hexpand(False)
        self._apply.set_receives_default(False)
        self._apply.connect("clicked", self._apply_clicked)
        self._footer_text = _label(classes=("dim-label", "caption"), wrap=True, expand=True)
        self._footer_text.set_xalign(1.0)
        footer.append(_h(self._keep, self._footer_text, self._apply, spacing=12))
        return footer

    def _refresh_apply(self):
        if self._busy:
            label = _("Applying Decisions…")
            message = _("Checking and restoring the reviewed files…")
        elif self.session.seconds:
            seconds = self.session.seconds
            label = _("Apply Decisions ({seconds} s)").format(seconds=seconds)
            message = ngettext("Available in {seconds} second.", "Available in {seconds} seconds.", seconds).format(seconds=seconds)
        else:
            label = _("Apply Decisions")
            message = _("Review the actions and click to confirm.") if self.session.ready else _("Resolve all pending decisions before applying.")
        self._apply_label.set_text(label)
        self._footer_text.set_text(message)
        self._apply.set_sensitive(self.session.ready and not self._busy)
        self._keep.set_sensitive(not self._busy)
        self._workspace.set_sensitive(not self._busy)

    def _mapped(self, *_):
        self.session.start()
        surface = self.get_surface()
        monitor = self.get_display().get_monitor_at_surface(surface) if surface else None
        if monitor:
            geometry = monitor.get_geometry()
            self.set_default_size(min(self.WIDTH, max(650, geometry.width-32)),
                                  min(self.HEIGHT, max(420, geometry.height-76)))
        self._refresh_apply()
        self._stop_timer()
        self._timer = GLib.timeout_add(100, self._tick)
        self._disconnect_surface_layout()
        if surface:
            self._layout_surface = surface
            self._surface_layout_handler = surface.connect("layout", self._surface_layout)

    def _tick(self):
        self._refresh_apply()
        if self.session.seconds:
            return GLib.SOURCE_CONTINUE
        self._timer = 0
        return GLib.SOURCE_REMOVE

    def _stop_timer(self):
        if self._timer:
            GLib.source_remove(self._timer)
            self._timer = 0

    def _disconnect_surface_layout(self):
        if self._layout_surface and self._surface_layout_handler:
            self._layout_surface.disconnect(self._surface_layout_handler)
        self._layout_surface = None
        self._surface_layout_handler = 0

    def _unmapped(self, *_):
        self._stop_timer()
        self._disconnect_surface_layout()

    def _apply_clicked(self, *_):
        if self._busy or self._disposed or not self.session.ready or not self.get_mapped():
            return
        self._busy = True
        self._error.set_visible(False)
        self._refresh_apply()
        self._on_apply(self, {path: action.value for path, action in self.session.actions.items()})

    def finish(self, error):
        if self._disposed:
            return
        self._busy = False
        if error:
            self._error.set_text(error)
            self._error.set_visible(True)
        self._refresh_apply()

    def dispose_operation(self):
        if self._disposed:
            return
        self._disposed = True
        self._busy = False
        self._stop_timer()
        self._disconnect_surface_layout()
        if self._detail_source:
            GLib.source_remove(self._detail_source)
            self._detail_source = 0
        Gtk.StyleContext.remove_provider_for_display(self.get_display(), self._style)

    def _close_requested(self, *_):
        if self._busy:
            return True
        self.dispose_operation()
        self._on_close(self)
        return False
