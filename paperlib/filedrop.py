"""Accept files dragged from Finder onto a Tk widget (AppKit through PyObjC, no tkdnd)."""
from collections import deque

from . import nativepdf

try:                                    # PyObjC is optional: without it, only "browse" works
    from AppKit import NSPasteboardTypeFileURL, NSView
    from Foundation import NSURL

    _COPY, _NONE = 1, 0                 # NSDragOperationCopy / NSDragOperationNone

    class PaperLibDropView(NSView):
        """Invisible layer over a Tk widget: takes file drags, lets every click through."""

        def hitTest_(self, _point):
            return None                 # mouse events keep going to Tk

        def draggingEntered_(self, sender):
            ok = bool(_paths(sender))
            self.events.append(("hover", ok))
            return _COPY if ok else _NONE

        def draggingUpdated_(self, sender):
            return _COPY if _paths(sender) else _NONE

        def draggingExited_(self, _sender):
            self.events.append(("hover", False))

        def prepareForDragOperation_(self, _sender):
            return True

        def performDragOperation_(self, sender):
            paths = _paths(sender)
            self.events.append(("hover", False))
            if paths:
                self.events.append(("drop", paths))
            return bool(paths)
except Exception:                       # pragma: no cover - non-mac / no PyObjC
    PaperLibDropView = None


def _paths(sender):
    urls = sender.draggingPasteboard().readObjectsForClasses_options_([NSURL], None) or []
    return [str(u.path()) for u in urls if u.isFileURL() and u.path()]


def available(widget):
    return PaperLibDropView is not None and nativepdf.available(widget)


class FileDrop:
    """Calls on_drop([path, …]) and on_hover(bool) from Tk's own event loop."""

    def __init__(self, host, on_drop, on_hover=None):
        self.host, self.on_drop = host, on_drop
        self.on_hover = on_hover or (lambda _on: None)
        self.content = nativepdf._nswindow(host).contentView()
        self.view = PaperLibDropView.alloc().initWithFrame_(
            nativepdf.host_rect(host, self.content))
        # AppKit callbacks only append here; Tk is never called from inside a Cocoa drag
        self.view.events = self.events = deque()
        self.view.registerForDraggedTypes_([NSPasteboardTypeFileURL])
        self.view.setHidden_(not host.winfo_ismapped())
        self.content.addSubview_(self.view)
        self._poll()

    def _poll(self):
        if self.view is None:
            return
        if not self.host.winfo_exists():
            self.close()
            return
        self.view.setHidden_(not self.host.winfo_ismapped())
        self.view.setFrame_(nativepdf.host_rect(self.host, self.content))
        self.host.after(100, self._poll)         # first, so a failing callback can't stop it
        while self.events:
            kind, val = self.events.popleft()
            (self.on_drop if kind == "drop" else self.on_hover)(val)

    def close(self):
        if self.view is not None:
            self.view.removeFromSuperview()
            self.view = None
