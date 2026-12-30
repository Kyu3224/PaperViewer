"""Native macOS PDF view (PDFKit, the engine behind Preview) inside a Tk frame."""
import ctypes
import sys
from collections import deque

try:                                    # PyObjC is optional
    import objc
    from AppKit import (NSApp, NSColor, NSEvent, NSFont, NSMakePoint, NSMakeRect, NSPointInRect,
                        NSPrintInfo, NSTextField, NSView)
    from Foundation import NSData, NSCaseInsensitiveSearch, NSNotificationCenter, NSObject
    from Quartz import (PDFAnnotation, PDFAnnotationSubtypeHighlight, PDFDestination, PDFDocument,
                        PDFView, PDFViewAnnotationHitNotification)
    _HAVE = sys.platform == "darwin"

    class PaperLibHitObserver(NSObject):
        """Clicks on annotations; Tk is never called from here, the reader polls `hits`."""

        def annotationHit_(self, note):
            self.hits.append((note.userInfo() or {}).get("PDFAnnotationHit"))

    class PaperLibNoteView(NSView):
        """Bubble with a highlight's note; the mouse goes through it to the PDF."""

        def hitTest_(self, _point):
            return None
except Exception:                       # pragma: no cover - non-mac / no PyObjC
    _HAVE = False

_KCROP = 1                              # kPDFDisplayBoxCropBox
_SINGLE_PAGE_CONTINUOUS = 1             # kPDFDisplaySinglePageContinuous
_SCALE_DOWN_TO_FIT = 2                  # kPDFPrintPageScaleDownToFit
_PANEL_EXTRAS = 4 | 8 | 16              # NSPrintPanelShows PaperSize | Orientation | Scaling


def _nswindow(widget):
    try:
        f = ctypes.CDLL(None).Tk_MacOSXGetNSWindowForDrawable
    except (AttributeError, OSError):
        return None
    f.restype, f.argtypes = ctypes.c_void_p, [ctypes.c_void_p]
    ptr = f(widget.winfo_id())
    return objc.objc_object(c_void_p=ptr) if ptr else None


def available(widget):
    if not _HAVE:
        return False
    try:
        return _nswindow(widget) is not None
    except Exception:
        return False


def host_rect(h, content):
    """The Tk widget `h` as a frame inside the window's content view."""
    top = h.winfo_toplevel()
    x = h.winfo_rootx() - top.winfo_rootx()
    y = h.winfo_rooty() - top.winfo_rooty()
    w, hh = max(1, h.winfo_width()), max(1, h.winfo_height())
    if not content.isFlipped():
        y = content.frame().size.height - y - hh
    return NSMakeRect(x, y, w, hh)


def print_operation(pdf_bytes, title):
    """(NSPrintOperation, None) or (None, why it cannot be printed)."""
    doc = PDFDocument.alloc().initWithData_(
        NSData.dataWithBytes_length_(pdf_bytes, len(pdf_bytes)))
    if doc is None or not doc.pageCount():
        return None, "The PDF could not be read."
    if doc.isLocked() or not doc.allowsPrinting():
        return None, "This PDF is protected and does not allow printing."
    op = doc.printOperationForPrintInfo_scalingMode_autoRotate_(
        NSPrintInfo.sharedPrintInfo().copy(), _SCALE_DOWN_TO_FIT, True)
    if op is None:
        return None, "macOS could not prepare the PDF for printing."
    op.setJobTitle_(title)
    return op, None


def print_pdf(widget, pdf_bytes, title):
    """Open the print dialog as a sheet on the widget's window; returns an error text or None.
    A sheet, not runOperation(): that would run a nested event loop inside a Tk callback."""
    win = _nswindow(widget)
    if win.attachedSheet() is not None:              # a dialog is already open
        return None
    op, error = print_operation(pdf_bytes, title)
    if error:
        return error
    panel = op.printPanel()
    panel.setOptions_(panel.options() | _PANEL_EXTRAS)
    op.runOperationModalForWindow_delegate_didRunSelector_contextInfo_(win, None, None, None)
    return None


class NativePDF:
    def __init__(self, host, pdf_bytes, bg="#f2f2f4"):
        self.host = host
        self.win = _nswindow(host)
        self.content = self.win.contentView()
        data = NSData.dataWithBytes_length_(pdf_bytes, len(pdf_bytes))
        self.doc = PDFDocument.alloc().initWithData_(data)
        pv = PDFView.alloc().initWithFrame_(self._rect())
        pv.setDisplayMode_(_SINGLE_PAGE_CONTINUOUS)
        pv.setDisplaysPageBreaks_(True)
        pv.setAutoScales_(True)
        pv.setBackgroundColor_(_color(bg))
        pv.setDocument_(self.doc)
        self.view = pv
        self.content.addSubview_(pv)
        self._hits, self._hit_i, self._term = [], -1, None
        self._marks = {}                       # highlight id -> [(page, annotation)]
        self._bubble = self._bubble_key = None  # note shown while the pointer is on a highlight
        self._observer = PaperLibHitObserver.alloc().init()
        self._observer.hits = self._clicks = deque()
        NSNotificationCenter.defaultCenter().addObserver_selector_name_object_(
            self._observer, b"annotationHit:", PDFViewAnnotationHitNotification, pv)
        self._alive = True
        host.bind("<Configure>", lambda e: self.place(), add="+")
        host.bind("<Map>", lambda e: self.show(True), add="+")
        host.bind("<Unmap>", lambda e: self.show(False), add="+")
        self._watch()

    # ---------------------------------------------------------- geometry
    def _rect(self):
        return host_rect(self.host, self.content)

    def place(self):
        if self._alive:
            r = self._rect()
            f = self.view.frame()
            if (f.origin.x, f.origin.y, f.size.width, f.size.height) != \
                    (r.origin.x, r.origin.y, r.size.width, r.size.height):
                self.view.setFrame_(r)

    def _watch(self):
        """Keep the view over the frame: sash drags, window resizes and layout changes do not
        always reach the host as <Configure>."""
        if not self._alive:
            return
        try:
            if self.host.winfo_exists():
                self.place()
                self.host.after(250, self._watch)
        except Exception:
            pass

    def show(self, on):
        if self._alive:
            self.view.setHidden_(not on)

    def close(self):
        if self._alive:
            self._alive = False
            NSNotificationCenter.defaultCenter().removeObserver_(self._observer)
            self.view.removeFromSuperview()
            self.view = None

    def focus_tk(self):
        """Give the keyboard back to Tk (e.g. after the PDF had it)."""
        if self.win.firstResponder() is not self.content:
            self.win.makeFirstResponder_(self.content)

    # ---------------------------------------------------------- pages / zoom
    def page_count(self):
        return self.doc.pageCount()

    def current_index(self):
        p = self.view.currentPage()
        return self.doc.indexForPage_(p) if p is not None else 0

    def zoom_in(self):
        self.view.setAutoScales_(False)
        self.view.zoomIn_(None)

    def zoom_out(self):
        self.view.setAutoScales_(False)
        self.view.zoomOut_(None)

    def fit(self):
        self.view.setAutoScales_(True)

    def zoom(self):
        """0 = fit width (auto), else the scale factor."""
        return 0.0 if self.view.autoScales() else float(self.view.scaleFactor())

    def set_zoom(self, z):
        if z and z > 0 and abs(z - 1.0) > 1e-6:      # old saves used 1.0 for "fit"
            self.view.setAutoScales_(False)
            self.view.setScaleFactor_(z)
        else:
            self.view.setAutoScales_(True)

    def position(self):
        """Reading position as a fraction of the document (0..1)."""
        d = self.view.currentDestination()
        n = max(1, self.page_count())
        if d is None or d.page() is None:
            return 0.0
        i = self.doc.indexForPage_(d.page())
        b = d.page().boundsForBox_(_KCROP)
        within = 1.0 - (d.point().y - b.origin.y) / max(1.0, b.size.height)
        return min(1.0, max(0.0, (i + min(1.0, max(0.0, within))) / n))

    def go_to_fraction(self, frac):
        n = self.page_count()
        if not n or not frac:
            return
        pos = min(frac, 0.9999) * n
        i = int(pos)
        page = self.doc.pageAtIndex_(i)
        b = page.boundsForBox_(_KCROP)
        y = b.origin.y + b.size.height * (1.0 - (pos - i))
        self.view.goToDestination_(
            PDFDestination.alloc().initWithPage_atPoint_(page, NSMakePoint(b.origin.x, y)))

    # ---------------------------------------------------------- selection
    def selection(self):
        """(text, page index) of the current text selection, or (None, None)."""
        s = self.view.currentSelection()
        if s is None:
            return None, None
        t = s.string()
        if not t or not t.strip():
            return None, None
        pages = s.pages()
        i = self.doc.indexForPage_(pages[0]) if pages and len(pages) else self.current_index()
        return str(t), i

    def copy(self):
        self.view.copy_(None)

    # ---------------------------------------------------------- highlights
    def selection_rects(self):
        """The selection as [[page, x0, y0, x1, y1], ...] in PDF coordinates, a box per line."""
        s, out = self.view.currentSelection(), []
        for line in (s.selectionsByLine() or []) if s is not None else []:
            for page in line.pages():
                b = line.boundsForPage_(page)
                if b.size.width > 0.5 and b.size.height > 0.5:
                    out.append([self.doc.indexForPage_(page)] + [round(float(v), 2) for v in (
                        b.origin.x, b.origin.y, b.origin.x + b.size.width,
                        b.origin.y + b.size.height)])
        return out

    def clear_selection(self):
        self.view.clearSelection()

    def set_mark(self, key, rects, color):
        """Draw (or redraw) a highlight: on screen only, the file is not touched."""
        self.drop_mark(key)
        made = self._marks[key] = []
        for i, x0, y0, x1, y1 in rects:
            page = self.doc.pageAtIndex_(i) if 0 <= i < self.page_count() else None
            if page is None:
                continue
            a = PDFAnnotation.alloc().initWithBounds_forType_withProperties_(
                NSMakeRect(x0, y0, x1 - x0, y1 - y0), PDFAnnotationSubtypeHighlight, None)
            a.setColor_(_color(color))
            page.addAnnotation_(a)
            made.append((page, a))

    def drop_mark(self, key):
        for page, a in self._marks.pop(key, ()):
            page.removeAnnotation_(a)

    def clicked_mark(self):
        """Id of the highlight clicked since the last call, or None."""
        found = None
        while self._clicks:
            hit = self._clicks.popleft()
            for key, made in self._marks.items():
                if any(a == hit for _p, a in made):
                    found = key
        return found

    def _pointer(self):
        """Mouse position in the PDF view; None while a button is down, a dialog is open or
        another app is in front."""
        if not NSApp().isActive() or NSEvent.pressedMouseButtons() \
                or self.win.attachedSheet() is not None:
            return None
        p = self.view.convertPoint_fromView_(self.win.mouseLocationOutsideOfEventStream(), None)
        return p if NSPointInRect(p, self.view.bounds()) else None

    def hovered_mark(self):
        """(highlight id, its box under the pointer in view coordinates) or (None, None)."""
        p = self._pointer() if self._marks else None
        page = self.view.pageForPoint_nearest_(p, False) if p is not None else None
        if page is None:
            return None, None
        at = self.view.convertPoint_toPage_(p, page)
        for key, made in reversed(list(self._marks.items())):
            for pg, a in made:
                if pg == page and NSPointInRect(at, a.bounds()):
                    return key, self.view.convertRect_fromPage_(a.bounds(), page)
        return None, None

    def show_note(self, text, box, bg, fg):
        """Bubble below (or above) `box`; does nothing when it is already there."""
        key = (text, round(box.origin.x), round(box.origin.y))
        if key == self._bubble_key:
            return
        self.hide_note()
        area = self.view.bounds().size
        width = max(80, min(340, area.width - 40))
        label = NSTextField.wrappingLabelWithString_(text)
        label.setSelectable_(False)
        label.setFont_(NSFont.systemFontOfSize_(13))
        label.setTextColor_(_color(fg))
        size = label.cell().cellSizeForBounds_(NSMakeRect(0, 0, width, 10000))
        w, h = min(width, size.width) + 1, min(size.height, max(20, area.height / 2))
        label.setFrame_(NSMakeRect(10, 7, w, h))
        w, h = w + 20, h + 14
        x = max(6, min(box.origin.x, area.width - w - 20))
        y = box.origin.y - h - 6
        if y < 4:                                    # no room below
            y = min(box.origin.y + box.size.height + 6, area.height - h - 4)
        v = PaperLibNoteView.alloc().initWithFrame_(NSMakeRect(x, y, w, h))
        v.setWantsLayer_(True)
        v.layer().setCornerRadius_(8)
        v.layer().setBackgroundColor_(_color(bg).CGColor())
        v.addSubview_(label)
        self.view.addSubview_(v)
        self._bubble, self._bubble_key = v, key

    def hide_note(self):
        if self._bubble is not None:
            self._bubble.removeFromSuperview()
        self._bubble = self._bubble_key = None

    def go_to(self, i, y):
        """Scroll to height `y` (PDF coordinates) of page i, with some space above."""
        page = self.doc.pageAtIndex_(i) if 0 <= i < self.page_count() else None
        if page is None:
            return
        b = page.boundsForBox_(_KCROP)
        y = b.origin.y + b.size.height if y is None else y + 60
        self.view.goToDestination_(PDFDestination.alloc().initWithPage_atPoint_(
            page, NSMakePoint(b.origin.x, min(y, b.origin.y + b.size.height))))

    def visible_clip(self):
        """(page index, (x0, y0, x1, y1) in PyMuPDF page coordinates) of the part of the page under
        the view's centre that is on screen."""
        v = self.view
        b = v.bounds()
        centre = NSMakePoint(b.origin.x + b.size.width / 2, b.origin.y + b.size.height / 2)
        page = v.pageForPoint_nearest_(centre, True)
        if page is None:
            return None, None
        r = v.convertRect_toPage_(b, page)
        crop = page.boundsForBox_(_KCROP)
        x0 = max(0.0, r.origin.x - crop.origin.x)
        x1 = min(crop.size.width, r.origin.x + r.size.width - crop.origin.x)
        top = crop.origin.y + crop.size.height
        y0 = max(0.0, top - (r.origin.y + r.size.height))
        y1 = min(crop.size.height, top - r.origin.y)
        if x1 - x0 < 5 or y1 - y0 < 5:
            return None, None
        return self.doc.indexForPage_(page), (x0, y0, x1, y1)

    # ---------------------------------------------------------- search
    def find(self, term, step):
        """Highlight every hit, move to the next/previous; returns (k, n)."""
        if term != self._term:
            self._term = term
            found = self.doc.findString_withOptions_(term, NSCaseInsensitiveSearch) or []
            self._hits = list(found)
            for s in self._hits:
                s.setColor_(NSColor.systemYellowColor())
            self.view.setHighlightedSelections_(self._hits or None)
            self._hit_i = -1 if step > 0 else 0
        if not self._hits:
            return 0, 0
        self._hit_i = (self._hit_i + step) % len(self._hits)
        s = self._hits[self._hit_i]
        self.view.setCurrentSelection_animate_(s, True)
        self.view.scrollSelectionToVisible_(None)
        return self._hit_i + 1, len(self._hits)

    def clear_find(self):
        self._hits, self._hit_i, self._term = [], -1, None
        self.view.setHighlightedSelections_(None)
        self.view.clearSelection()


def _color(hexstr):
    h = hexstr.lstrip("#")
    r, g, b = (int(h[k:k + 2], 16) / 255 for k in (0, 2, 4))
    return NSColor.colorWithSRGBRed_green_blue_alpha_(r, g, b, 1.0)
