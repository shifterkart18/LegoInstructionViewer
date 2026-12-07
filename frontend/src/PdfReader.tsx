import {
  useCallback,
  useEffect,
  useImperativeHandle,
  useRef,
  useState,
  type KeyboardEvent as ReactKeyboardEvent,
  type Ref,
} from "react";
import {
  GlobalWorkerOptions,
  getDocument,
  type PDFDocumentLoadingTask,
  type PDFDocumentProxy,
} from "pdfjs-dist";
import {
  EventBus,
  PDFLinkService,
  PDFViewer,
} from "pdfjs-dist/web/pdf_viewer.mjs";
import "pdfjs-dist/web/pdf_viewer.css";
import {
  api,
  reportClientError,
  type ArchiveFile,
  type ReadingState,
} from "./api";

GlobalWorkerOptions.workerSrc = new URL(
  "pdfjs-dist/build/pdf.worker.min.mjs",
  import.meta.url,
).toString();

const MIN_SCALE = 0.25;
const MAX_SCALE = 5;
const ZOOM_STEP = 1.2;
const SAVE_DELAY_MS = 700;
/** Named scale modes that depend on the container size and must be re-applied on resize. */
const FLUID_SCALES = new Set(["page-fit", "page-width", "auto"]);

export interface ReaderHandle {
  goToPage: (page: number) => void;
}

interface Props {
  booklet: ArchiveFile;
  onPageChange: (page: number) => void;
  bookletIndex: number;
  bookletCount: number;
  onSelectBooklet: (index: number) => void;
  focusMode: boolean;
  onFocusModeChange: (value: boolean) => void;
  ref?: Ref<ReaderHandle>;
}

function isEditableTarget(target: EventTarget | null): boolean {
  if (!(target instanceof HTMLElement)) return false;
  return (
    target.isContentEditable ||
    target instanceof HTMLInputElement ||
    target instanceof HTMLTextAreaElement ||
    target instanceof HTMLSelectElement
  );
}

export function PdfReader({
  booklet,
  onPageChange,
  bookletIndex,
  bookletCount,
  onSelectBooklet,
  focusMode,
  onFocusModeChange,
  ref,
}: Props) {
  const sectionRef = useRef<HTMLElement>(null);
  const containerRef = useRef<HTMLDivElement>(null);
  const viewerRef = useRef<HTMLDivElement>(null);
  const pdfViewerRef = useRef<PDFViewer | null>(null);
  // Page to return to after a layout change such as entering focus mode,
  // which otherwise lets the browser's scroll clamping move to another page.
  const resizeAnchorPage = useRef<number | null>(null);
  const [page, setPage] = useState(1);
  const [pageDraft, setPageDraft] = useState("1");
  const [pages, setPages] = useState(0);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(true);
  const [reloadToken, setReloadToken] = useState(0);

  useEffect(() => {
    let cancelled = false;
    // Position saving stays off until the saved position has been restored,
    // so the initial layout never overwrites the stored reading state.
    let ready = false;
    let saveTimer: number | null = null;
    let resizeFrame: number | null = null;
    let loadingTask: PDFDocumentLoadingTask | null = null;
    setLoading(true);
    setError("");
    setPages(0);
    const container = containerRef.current;
    const viewerElement = viewerRef.current;
    if (!container || !viewerElement) {
      return;
    }

    const eventBus = new EventBus();
    const linkService = new PDFLinkService({ eventBus });
    let viewer: PDFViewer;
    try {
      viewer = new PDFViewer({
        container,
        viewer: viewerElement,
        eventBus,
        linkService,
        textLayerMode: 1,
        annotationMode: 2,
      });
    } catch (setupError) {
      const message =
        setupError instanceof Error ? setupError.message : String(setupError);
      reportClientError(message, `PDF viewer setup booklet=${booklet.id}`);
      setError(message);
      return;
    }
    linkService.setViewer(viewer);
    pdfViewerRef.current = viewer;

    // The position is captured while the reader is on screen. When the reader
    // closes, React has already detached the container, so reading its scroll
    // offsets during the final save would always give 0.
    let snapshot: Omit<ReadingState, "file_revision"> | null = null;
    const capture = () => {
      snapshot = {
        page_number: viewer.currentPageNumber,
        scale_value: String(viewer.currentScaleValue || "page-fit"),
        scroll_left: container.scrollLeft,
        scroll_top: container.scrollTop,
        rotation: viewer.pagesRotation,
      };
    };
    const save = () => {
      saveTimer = null;
      if (!ready || !snapshot) {
        return;
      }
      void api(`/api/booklets/${booklet.id}/reading-state`, {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        // keepalive lets the final save finish while the reader is closing.
        keepalive: true,
        body: JSON.stringify({ ...snapshot, file_revision: booklet.revision }),
      }).catch(() => undefined);
    };
    const scheduleSave = () => {
      if (!ready) return;
      capture();
      if (saveTimer !== null) window.clearTimeout(saveTimer);
      saveTimer = window.setTimeout(save, SAVE_DELAY_MS);
    };
    const flushSave = () => {
      if (saveTimer === null) return;
      window.clearTimeout(saveTimer);
      save();
    };
    const flushWhenHidden = () => {
      if (document.visibilityState === "hidden") flushSave();
    };

    eventBus.on("pagechanging", ({ pageNumber }: { pageNumber: number }) => {
      setPage(pageNumber);
      onPageChange(pageNumber);
      scheduleSave();
    });
    eventBus.on("updateviewarea", scheduleSave);
    window.addEventListener("pagehide", flushSave);
    document.addEventListener("visibilitychange", flushWhenHidden);

    const resizeObserver = new ResizeObserver(() => {
      if (resizeFrame !== null) return;
      resizeFrame = requestAnimationFrame(() => {
        resizeFrame = null;
        if (!viewer.pdfDocument) return;
        // Re-fitting scrolls to PDF.js's last recorded location, which can lag
        // behind a page change made just before the resize, so keep the page.
        const anchor = resizeAnchorPage.current ?? viewer.currentPageNumber;
        resizeAnchorPage.current = null;
        const scaleValue = String(viewer.currentScaleValue || "");
        if (FLUID_SCALES.has(scaleValue)) {
          viewer.currentScaleValue = scaleValue;
        }
        if (viewer.currentPageNumber !== anchor) {
          viewer.currentPageNumber = anchor;
        }
      });
    });
    resizeObserver.observe(container);

    const onWheel = (event: WheelEvent) => {
      if (!event.ctrlKey || !viewer.pdfDocument) return;
      event.preventDefault();
      const factor = event.deltaY < 0 ? ZOOM_STEP : 1 / ZOOM_STEP;
      viewer.currentScale = Math.min(
        Math.max(viewer.currentScale * factor, MIN_SCALE),
        MAX_SCALE,
      );
    };
    container.addEventListener("wheel", onWheel, { passive: false });

    loadingTask = getDocument({
      url: `/api/booklets/${booklet.id}/content`,
      cMapUrl: "/pdfjs/cmaps/",
      cMapPacked: true,
      standardFontDataUrl: "/pdfjs/standard_fonts/",
      wasmUrl: "/pdfjs/wasm/",
      iccUrl: "/pdfjs/iccs/",
    });

    const load = async () => {
      try {
        const [state, pdfDocument] = await Promise.all([
          api<ReadingState | null>(`/api/booklets/${booklet.id}/reading-state`),
          loadingTask!.promise,
        ]);
        if (cancelled) {
          return;
        }
        eventBus.on("pagesinit", () => {
          const compatible = state?.file_revision === booklet.revision;
          viewer.pagesRotation = state?.rotation ?? 0;
          viewer.currentScaleValue = state?.scale_value || "page-fit";
          viewer.currentPageNumber = Math.min(
            Math.max(state?.page_number ?? 1, 1),
            pdfDocument.numPages,
          );
          requestAnimationFrame(() => {
            if (cancelled) return;
            if (compatible && state) {
              container.scrollLeft = state.scroll_left;
              container.scrollTop = state.scroll_top;
              // The page number wins if the saved scroll offset disagrees.
              const savedPage = Math.min(
                Math.max(state.page_number, 1),
                pdfDocument.numPages,
              );
              if (viewer.currentPageNumber !== savedPage) {
                viewer.currentPageNumber = savedPage;
              }
            }
            ready = true;
            // Record the open so this booklet counts as the set's last read.
            scheduleSave();
            setLoading(false);
            // Take keyboard focus only if the user isn't busy elsewhere.
            const active = document.activeElement;
            if (
              !active ||
              active === document.body ||
              sectionRef.current?.contains(active)
            ) {
              container.focus({ preventScroll: true });
            }
          });
        });
        viewer.setDocument(pdfDocument);
        linkService.setDocument(pdfDocument);
        setPages(pdfDocument.numPages);
      } catch (loadError) {
        if (cancelled) return;
        const message =
          loadError instanceof Error ? loadError.message : String(loadError);
        reportClientError(message, `PDF load booklet=${booklet.id}`);
        setError(message);
        setLoading(false);
      }
    };
    void load();

    return () => {
      flushSave();
      cancelled = true;
      ready = false;
      window.removeEventListener("pagehide", flushSave);
      document.removeEventListener("visibilitychange", flushWhenHidden);
      container.removeEventListener("wheel", onWheel);
      resizeObserver.disconnect();
      if (resizeFrame !== null) cancelAnimationFrame(resizeFrame);
      pdfViewerRef.current = null;
      // Detach the document before destroying it so no page keeps rendering.
      viewer.setDocument(null as unknown as PDFDocumentProxy);
      linkService.setDocument(null);
      // Destroying the loading task also aborts an unfinished download and
      // destroys the loaded document.
      void loadingTask?.destroy();
    };
  }, [booklet.id, booklet.revision, onPageChange, reloadToken]);

  useEffect(() => {
    setPageDraft(String(page));
  }, [page]);

  const changePage = useCallback(
    (value: number) => {
      const viewer = pdfViewerRef.current;
      if (!viewer || pages === 0 || !Number.isFinite(value)) {
        return;
      }
      const target = Math.min(Math.max(Math.round(value), 1), pages);
      // Re-requesting the current page makes PDF.js re-scroll and can report a
      // stale page from a pending scroll update, so leave it alone.
      if (target !== viewer.currentPageNumber) viewer.currentPageNumber = target;
    },
    [pages],
  );

  const stepPage = (delta: number) => {
    const viewer = pdfViewerRef.current;
    if (viewer) changePage(viewer.currentPageNumber + delta);
  };

  useImperativeHandle(ref, () => ({ goToPage: changePage }), [changePage]);

  const zoomBy = (factor: number) => {
    const viewer = pdfViewerRef.current;
    if (!viewer) return;
    viewer.currentScale = Math.min(
      Math.max(viewer.currentScale * factor, MIN_SCALE),
      MAX_SCALE,
    );
  };
  const setScaleValue = (value: string) => {
    const viewer = pdfViewerRef.current;
    if (viewer) viewer.currentScaleValue = value;
  };
  const rotate = () => {
    const viewer = pdfViewerRef.current;
    if (viewer) viewer.pagesRotation = (viewer.pagesRotation + 90) % 360;
  };

  const commitPageDraft = () => {
    const value = Number(pageDraft);
    if (pageDraft.trim() === "" || !Number.isFinite(value)) {
      setPageDraft(String(page));
      return;
    }
    changePage(value);
    // Show the clamped page if the typed value was out of range.
    setPageDraft(String(Math.min(Math.max(Math.round(value), 1), pages || 1)));
  };

  const toggleFocusMode = (value: boolean) => {
    const viewer = pdfViewerRef.current;
    if (viewer?.pdfDocument) resizeAnchorPage.current = viewer.currentPageNumber;
    onFocusModeChange(value);
  };

  const hasPreviousBooklet = bookletIndex > 0;
  const hasNextBooklet = bookletIndex < bookletCount - 1;

  const handleKeyDown = (event: ReactKeyboardEvent<HTMLElement>) => {
    if (event.altKey || event.ctrlKey || event.metaKey) return;
    if (event.key === "Escape" && focusMode) {
      event.preventDefault();
      toggleFocusMode(false);
      return;
    }
    if (isEditableTarget(event.target) || pages === 0) return;
    switch (event.key) {
      case "ArrowRight":
      case "PageDown":
      case "n":
        stepPage(1);
        break;
      case "ArrowLeft":
      case "PageUp":
      case "p":
        stepPage(-1);
        break;
      case "Home":
        changePage(1);
        break;
      case "End":
        changePage(pages);
        break;
      case "+":
      case "=":
        zoomBy(ZOOM_STEP);
        break;
      case "-":
        zoomBy(1 / ZOOM_STEP);
        break;
      case "0":
        setScaleValue("page-fit");
        break;
      case "w":
        setScaleValue("page-width");
        break;
      case "r":
        rotate();
        break;
      case "f":
        toggleFocusMode(!focusMode);
        break;
      case "]":
        if (hasNextBooklet) onSelectBooklet(bookletIndex + 1);
        break;
      case "[":
        if (hasPreviousBooklet) onSelectBooklet(bookletIndex - 1);
        break;
      default:
        return;
    }
    event.preventDefault();
  };

  useEffect(() => {
    if (focusMode) containerRef.current?.focus({ preventScroll: true });
  }, [focusMode]);

  if (error) {
    return (
      <div className="error-panel">
        This instruction booklet could not be opened.
        <button onClick={() => setReloadToken((value) => value + 1)}>
          Retry booklet
        </button>
      </div>
    );
  }

  const onLastPage = pages > 0 && page >= pages;

  return (
    <section
      ref={sectionRef}
      className={focusMode ? "reader reader--focus" : "reader"}
      onKeyDown={handleKeyDown}
      aria-label={focusMode ? `${booklet.display_name} (focus mode)` : undefined}
    >
      <div className="reader-toolbar" role="toolbar" aria-label="PDF controls">
        <button
          onClick={() => changePage(page - 1)}
          disabled={page <= 1}
          aria-label="Previous page"
          title="Previous page (Left arrow, Page Up)"
        >
          Previous
        </button>
        <label>
          Page
          <input
            type="text"
            inputMode="numeric"
            value={pageDraft}
            aria-label="Current page"
            onChange={(event) =>
              setPageDraft(event.target.value.replace(/[^0-9]/g, ""))
            }
            onBlur={commitPageDraft}
            onKeyDown={(event) => {
              if (event.key === "Enter") {
                event.preventDefault();
                commitPageDraft();
                // Hand keyboard focus back to the pages after the navigation;
                // moving it during the commit can cancel the page scroll.
                requestAnimationFrame(() =>
                  containerRef.current?.focus({ preventScroll: true }),
                );
              } else if (event.key === "Escape") {
                event.preventDefault();
                event.stopPropagation();
                setPageDraft(String(page));
              }
            }}
          />
          <span aria-live="polite">of {pages || "?"}</span>
        </label>
        <button
          onClick={() => changePage(page + 1)}
          disabled={pages === 0 || page >= pages}
          aria-label="Next page"
          title="Next page (Right arrow, Page Down)"
        >
          Next
        </button>
        <button
          disabled={pages === 0}
          onClick={() => zoomBy(1 / ZOOM_STEP)}
          title="Zoom out (-, Ctrl+scroll)"
        >
          Zoom out
        </button>
        <button
          disabled={pages === 0}
          onClick={() => zoomBy(ZOOM_STEP)}
          title="Zoom in (+, Ctrl+scroll)"
        >
          Zoom in
        </button>
        <button
          disabled={pages === 0}
          onClick={() => setScaleValue("page-width")}
          title="Fit width (W)"
        >
          Fit width
        </button>
        <button
          disabled={pages === 0}
          onClick={() => setScaleValue("page-fit")}
          title="Fit page (0)"
        >
          Fit page
        </button>
        <button disabled={pages === 0} onClick={rotate} title="Rotate (R)">
          Rotate
        </button>
        <button
          className="reader-focus-toggle"
          aria-pressed={focusMode}
          onClick={() => toggleFocusMode(!focusMode)}
          title={focusMode ? "Exit focus mode (Esc)" : "Focus mode (F)"}
        >
          {focusMode ? "Exit focus mode" : "Focus mode"}
        </button>
        {bookletCount > 1 && (
          <div className="reader-booklets" role="group" aria-label="Booklets">
            <button
              onClick={() => onSelectBooklet(bookletIndex - 1)}
              disabled={!hasPreviousBooklet}
              aria-label="Previous booklet"
              title="Previous booklet ([)"
            >
              ‹
            </button>
            <span>
              Booklet {bookletIndex + 1} of {bookletCount}
            </span>
            <button
              onClick={() => onSelectBooklet(bookletIndex + 1)}
              disabled={!hasNextBooklet}
              aria-label="Next booklet"
              title="Next booklet (])"
            >
              ›
            </button>
          </div>
        )}
        {onLastPage && hasNextBooklet && (
          <button
            className="reader-continue"
            onClick={() => onSelectBooklet(bookletIndex + 1)}
          >
            Continue to booklet {bookletIndex + 2}
          </button>
        )}
      </div>
      <div className="pdf-stage">
        {loading && (
          <div className="reader-status" role="status">
            Loading instruction booklet...
          </div>
        )}
        <div
          className="pdf-container"
          ref={containerRef}
          tabIndex={0}
          aria-label="Booklet pages"
        >
          <div className="pdfViewer" ref={viewerRef} />
        </div>
      </div>
    </section>
  );
}
