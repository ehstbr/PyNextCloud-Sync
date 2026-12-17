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
        paths = tuple(f"folder-{i//15}/file-{i:03}.txt" for i in range(150))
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
        w._toggle_details(True)
        spin()
        self.assertTrue(w._details_open)
        w._folder_selection.set_selected(1)
        spin()
        self.assertEqual(w._visible.get_n_items(), 15)
        w._folder_selection.set_selected(0)
        spin()
        self.assertEqual(w._visible.get_n_items(), 150)
        w._toggle_details(False)
        self.assertEqual(w.session.actions[paths[1]], ReviewAction.RESTORE)
        self.assertTrue(w._apply.get_sensitive())
        w._apply.emit("clicked")
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][paths[1]], "restore")
        self.assertEqual(len(calls[0]), 150)
        w.finish(None)
        w.close()
        spin()
