from __future__ import annotations

import time
import unittest

from pynextcloud_sync.core.safety import SafetyAlert
from pynextcloud_sync.core.safety_review import ReviewAction


class SafetyReviewWindowTests(unittest.TestCase):
    def test_real_widgets_countdown_filter_and_details(self):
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
        def spin():
            end = time.monotonic() + .1
            while time.monotonic() < end:
                while context.pending(): context.iteration(False)
                time.sleep(.005)
        w.present()
        spin()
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
        w._assign((paths[1],), ReviewAction.RESTORE)
        w._assign((paths[2],), ReviewAction.PENDING)
        self.assertFalse(w._apply.get_sensitive())
        w._pending_only = True
        w._refilter()
        self.assertEqual(w._visible.get_n_items(), 1)
        w._assign((paths[2],), ReviewAction.DELETE)
        w._pending_only = False
        w._refilter()
        self.assertEqual(w._visible.get_n_items(), 150)
        # Regression: opening details on a small monitor must not put an
        # overlay on top of the list or reset the safety review session.
        w._monitor_width = lambda: 1366
        w.set_default_size(1140, 692)
        spin()
        closed = (w.get_surface().get_width(), w.get_surface().get_height())
        w._set_checked(w._by_path[paths[0]], True)
        deadline = w.session.deadline
        def assert_docked():
            self.assertIs(w._details.get_parent(), w._outer)
            self.assertTrue(w._details.get_visible())
            self.assertTrue(w._center.get_visible())
            ok, center = w._center.compute_bounds(w._outer)
            self.assertTrue(ok)
            ok, panel = w._details.compute_bounds(w._outer)
            self.assertTrue(ok)
            self.assertLessEqual(center.get_x() + center.get_width(), panel.get_x() + 1)
            self.assertLessEqual(panel.get_x() + panel.get_width(), w._outer.get_width() + 1)
        w._toggle_details(True)
        spin()
        self.assertTrue(w._details_open)
        assert_docked()
        self.assertTrue(w._sidebar.get_visible())
        self.assertLessEqual(w.get_surface().get_width(), 1366)
        self.assertEqual(w.get_surface().get_height(), closed[1])
        self.assertEqual(w.session.deadline, deadline)
        self.assertIn(paths[0], w.session.selected)
        w._folder_selection.set_selected(1)
        spin()
        self.assertEqual(w._visible.get_n_items(), 15)
        w._folder_selection.set_selected(0)
        spin()
        self.assertEqual(w._visible.get_n_items(), 150)
        w._toggle_details(False)
        spin()
        self.assertFalse(w._details.get_visible())
        self.assertEqual(w.get_surface().get_width(), closed[0])
        # An even narrower display keeps navigation available in a dropdown,
        # including when the folder names contain very long relative paths.
        w._monitor_width = lambda: 1024
        w.set_default_size(992, 692)
        spin()
        w._toggle_details(True)
        spin()
        assert_docked()
        self.assertLessEqual(w.get_surface().get_width(), 1024)
        self.assertFalse(w._sidebar.get_visible())
        self.assertTrue(w._compact_folders.get_visible())
        w._compact_folders.set_selected(10)
        spin()
        self.assertEqual(w._folder_selection.get_selected(), 10)
        self.assertEqual(w._visible.get_n_items(), 15)
        w._compact_folders.set_selected(0)
        spin()
        self.assertEqual(w._visible.get_n_items(), 150)
        w._toggle_details(False)
        spin()
        self.assertTrue(w._sidebar.get_visible())
        self.assertFalse(w._compact_folders.get_visible())
        self.assertFalse(w._details.get_visible())
        self.assertEqual(w.session.deadline, deadline)
        self.assertEqual(w.session.actions[paths[1]], ReviewAction.RESTORE)
        self.assertTrue(w._apply.get_sensitive())
        w._apply.emit("clicked")
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][paths[1]], "restore")
        self.assertEqual(len(calls[0]), 150)
        w.finish(None)
        w.close()
        spin()
