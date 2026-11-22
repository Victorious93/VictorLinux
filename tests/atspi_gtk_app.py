import gi
gi.require_version("Gtk", "3.0")
from gi.repository import Gtk, GLib
w = Gtk.Window(title="Victor read test")
box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
tv = Gtk.TextView(); tv.get_buffer().set_text("Hello from the owner's desktop. Secret-free sentence.")
b = tv.get_buffer(); b.select_range(b.get_iter_at_offset(0), b.get_iter_at_offset(26))
pw = Gtk.Entry(); pw.set_visibility(False); pw.set_text("hunter2-PASSWORD"); pw.select_region(0, -1)
box.pack_start(tv, True, True, 0); box.pack_start(pw, False, False, 0)
w.add(box); w.set_default_size(400, 200); w.connect("destroy", Gtk.main_quit); w.show_all(); w.present()
GLib.timeout_add_seconds(40, Gtk.main_quit); Gtk.main()
