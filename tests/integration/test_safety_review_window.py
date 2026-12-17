from __future__ import annotations

import time
import unittest

from pynextcloud_sync.core.safety import SafetyAlert
from pynextcloud_sync.core.safety_review import ReviewAction


class SafetyReviewWindowTests(unittest.TestCase):
    def test_real_widgets_countdown_filter_and_file_actions(self):
        try:
            import gi
            gi.require_version("Gtk", "4.0")
            gi.require_version("Adw", "1")
            from gi.repository import Adw, Gdk, Gio, GLib, Gtk
            if not Gtk.init_check():
                self.skipTest("No GTK display")
        except (ImportError, ValueError):
            self.skipTest("GTK 4/Libadwaita are unavailable")
        from pynextcloud_sync.ui.safety_review import SafetyReviewWindow
        from pynextcloud_sync.util.paths import bundled_icon_theme_path
        app = Adw.Application(application_id="org.example.PyNextCloudSafetyReviewTest",
                              flags=Gio.ApplicationFlags.NON_UNIQUE)
        app.register(None)
        theme = Gtk.IconTheme.get_for_display(Gdk.Display.get_default())
        theme.add_search_path(str(bundled_icon_theme_path()))
        theme.add_search_path(str(bundled_icon_theme_path() / "hicolor/scalable/apps"))
        # More than the old eight-item sample: the entire review must exist.
        paths = tuple(f"folder-{i//15}/{'nested-folder-with-a-long-name/' * 4 if i//15 == 9 else ''}file-{i:03}.txt" for i in range(150))
        alert = SafetyAlert("mass_local_deletion", "fixture", paths, 200, 50, "fixture-token")
        calls = []
        w = SafetyReviewWindow(app, alert, parent=None,
                               on_apply=lambda _, choices: calls.append(choices),
                               on_close=lambda *_: None)
        self.addCleanup(w.destroy)
        now = [100.0]
        w.session.clock = lambda: now[0]
        context = GLib.MainContext.default()
        def spin(duration=.1):
            end = time.monotonic() + duration
            while time.monotonic() < end:
                while context.pending(): context.iteration(False)
                time.sleep(.005)

        def row(path):
            return next(li for li in w._bound_rows if li.get_item().path == path)

        def choose(menu, choice):
            popover = menu.get_popover()
            menu.popup()
            spin()
            self.assertTrue(popover.get_visible())
            buttons = []
            child = popover.get_child().get_first_child()
            while child is not None:
                if isinstance(child, Gtk.Button):
                    buttons.append(child)
                child = child.get_next_sibling()
            self.assertEqual(len(buttons), 3)
            buttons[(ReviewAction.RESTORE, ReviewAction.DELETE, ReviewAction.PENDING).index(choice)].emit("clicked")
            spin()

        w.present()
        spin()
        # Only folder navigation and the complete file list remain. There is
        # no hidden third pane or inspection selection to resize the window.
        self.assertIs(w._outer.get_first_child(), w._sidebar)
        self.assertIs(w._sidebar.get_next_sibling(), w._center)
        self.assertIsNone(w._center.get_next_sibling())
        self.assertIsInstance(w._file_view.get_model(), Gtk.NoSelection)
        self.assertFalse(hasattr(w, "_show_details"))
        self.assertFalse(hasattr(w, "_details"))
        self.assertEqual(w._visible.get_n_items(), 150)
        self.assertTrue(all(a == ReviewAction.DELETE for a in w.session.actions.values()))
        self.assertFalse(w._apply.get_sensitive())
        w._apply.emit("clicked")
        self.assertFalse(calls)
        now[0] += 4.99
        w._refresh_apply()
        self.assertFalse(w._apply.get_sensitive())
        now[0] += .02
        w._refresh_apply()
        self.assertTrue(w._apply.get_sensitive())
        self.assertFalse(calls)
        deadline = w.session.deadline
        initial_size = (w.get_surface().get_width(), w.get_surface().get_height())
        # Every action remains reachable through the actual menus and checkboxes.
        choose(w._batch_all, ReviewAction.PENDING)
        self.assertTrue(all(a == ReviewAction.PENDING for a in w.session.actions.values()))
        self.assertFalse(w._apply.get_sensitive())
        choose(w._batch_all, ReviewAction.DELETE)
        choose(row(paths[1])._parts[4], ReviewAction.RESTORE)
        self.assertEqual(w.session.actions[paths[1]], ReviewAction.RESTORE)
        self.assertEqual(row(paths[1])._parts[2].get_tooltip_text(), paths[1])
        self.assertFalse(w.session.selected)
        choose(row(paths[2])._parts[4], ReviewAction.PENDING)
        self.assertFalse(w._apply.get_sensitive())
        w._filter_dropdown.set_selected(1)
        spin()
        self.assertEqual(w._visible.get_n_items(), 1)
        choose(row(paths[2])._parts[4], ReviewAction.DELETE)
        self.assertEqual(w._visible.get_n_items(), 0)
        w._filter_dropdown.set_selected(0)
        spin()
        self.assertEqual(w._visible.get_n_items(), 150)

        row(paths[3])._parts[0].set_active(True)
        row(paths[4])._parts[0].set_active(True)
        self.assertEqual(w.session.selected, {paths[3], paths[4]})
        self.assertTrue(w._check_all.get_inconsistent())
        choose(w._batch_selection, ReviewAction.RESTORE)
        self.assertEqual(w.session.actions[paths[3]], ReviewAction.RESTORE)
        self.assertEqual(w.session.actions[paths[4]], ReviewAction.RESTORE)
        self.assertEqual(w.session.actions[paths[5]], ReviewAction.DELETE)
        self.assertEqual((w.get_surface().get_width(), w.get_surface().get_height()), initial_size)

        w._folder_selection.set_selected(10)
        spin()
        self.assertEqual(w._visible.get_n_items(), 15)
        self.assertFalse(w._folder_heading.get_visible())
        self.assertTrue(w._folder_batch_child.get_visible())
        self.assertFalse(w.session.selected)
        w._check_all.set_active(True)
        self.assertEqual(w.session.selected, set(paths[-15:]))
        w._check_all.set_active(False)
        self.assertFalse(w.session.selected)
        choose(w._batch_folder, ReviewAction.RESTORE)
        self.assertTrue(all(w.session.actions[p] == ReviewAction.RESTORE for p in paths[-15:]))
        self.assertEqual(w.session.actions[paths[5]], ReviewAction.DELETE)
        w._folder_selection.set_selected(0)
        spin()
        self.assertEqual(w._visible.get_n_items(), 150)
        self.assertTrue(w._folder_heading.get_visible())
        w._search.set_text("file-149.txt")
        spin(.3)
        self.assertEqual(w._visible_paths(), (paths[-1],))
        w._search.set_text("")
        spin(.3)
        self.assertEqual(w._visible.get_n_items(), 150)

        # At a narrower width both columns remain visible; row actions do not
        # cause automatic expansion or reset the already reviewed decisions.
        w.set_default_size(992, 692)
        spin()
        self.assertLessEqual(w.get_surface().get_width(), 1024)
        self.assertTrue(w._sidebar.get_visible())
        self.assertTrue(w._center.get_visible())
        ok, sidebar = w._sidebar.compute_bounds(w._outer)
        self.assertTrue(ok)
        ok, center = w._center.compute_bounds(w._outer)
        self.assertTrue(ok)
        self.assertLessEqual(sidebar.get_x() + sidebar.get_width(), center.get_x() + 1)
        self.assertLessEqual(center.get_x() + center.get_width(), w._outer.get_width() + 1)
        self.assertEqual(w.session.deadline, deadline)
        self.assertEqual(w.session.actions[paths[1]], ReviewAction.RESTORE)
        self.assertTrue(w._apply.get_sensitive())
        w._apply.emit("clicked")
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][paths[1]], "restore")
        self.assertEqual(calls[0][paths[3]], "restore")
        self.assertEqual(calls[0][paths[5]], "delete")
        self.assertEqual(calls[0][paths[-1]], "restore")
        self.assertEqual(len(calls[0]), 150)
        self.assertFalse(w._apply.get_sensitive())
        w._apply.emit("clicked")
        self.assertEqual(len(calls), 1)
        w.finish(None)
        w.close()
        spin()
