import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  api,
  type ArchiveFile,
  type Bookmark,
  type DuplicateDecision,
  type DuplicateGroup,
  type DuplicateReviewStatus,
  type InventoryPart,
  type InstructionDiscoveryResult,
  type LastViewedSet,
  type MetadataRanking,
  type PageNote,
  type PdfStatistics,
  type RichSetMetadata,
  type SetDetail,
  type SetSummary,
  type Theme,
} from "./api";
import { PdfReader, type ReaderHandle } from "./PdfReader";

interface Status {
  sets: number;
  booklets: number;
  images: number;
  image_sets: number;
  scan: {
    running: boolean;
    mode: string;
    sets: number;
    files: number;
    error: string | null;
  };
  completeness: {
    available: boolean;
    error: string | null;
    expected_sets: number;
    available_sets: number;
    missing_sets: number;
    catalog_review_sets: number;
  };
  metadata_download: {
    running: boolean;
    current_file: string | null;
    completed_files: number;
    total_files: number;
    error: string | null;
  };
  metadata: {
    available: boolean;
    imported_at?: string;
  };
  pdf_metadata: {
    running: boolean;
    completed: number;
    total: number;
    current_file: string | null;
    error: string | null;
  };
}

type ViewerPanel = "browser" | "rankings" | "duplicates";

interface ViewerHistoryState {
  legoViewerPanel: ViewerPanel;
}

function viewerPanelFromHistory(state: unknown): ViewerPanel {
  if (
    typeof state === "object"
    && state !== null
    && "legoViewerPanel" in state
  ) {
    const panel = (state as Partial<ViewerHistoryState>).legoViewerPanel;
    if (panel === "rankings" || panel === "duplicates") return panel;
  }
  return "browser";
}

function catalogKey(value: string): string {
  return formatCatalogLabel(value).trim().toLocaleLowerCase();
}

function mergeCatalogThemes(
  local: Theme[],
  catalog: Theme[],
  syntheticOffset: number,
): Theme[] {
  const merged = new Map<string, Theme>();
  for (const item of local) {
    merged.set(catalogKey(item.name), {
      ...item,
      local_id: item.id,
    });
  }
  for (const item of catalog) {
    const key = catalogKey(item.name);
    const existing = merged.get(key);
    if (existing) {
      merged.set(key, {
        ...existing,
        set_count: existing.set_count + item.set_count,
        catalog_id: item.id,
      });
    } else {
      merged.set(key, {
        ...item,
        id: -(syntheticOffset + item.id),
        catalog_id: item.id,
      });
    }
  }
  return [...merged.values()].sort((left, right) =>
    left.name.localeCompare(right.name, undefined, {
      numeric: true,
      sensitivity: "base",
    }),
  );
}

function normalizedSetNumber(value: string): string {
  return value.replace(/[^A-Za-z0-9]/g, "").toLocaleLowerCase();
}

function mergeCatalogSets(
  local: SetSummary[],
  catalog: SetSummary[],
  query: string,
): SetSummary[] {
  const localNumbers = new Set(
    local.map((item) => normalizedSetNumber(item.set_number)),
  );
  const seen = new Set(localNumbers);
  const items = [...local];
  for (const item of catalog) {
    const identities = [
      item.set_number,
      ...(item.equivalent_set_numbers ?? []),
    ].map(normalizedSetNumber);
    if (identities.some((identity) => localNumbers.has(identity))) {
      continue;
    }
    const identity = identities[0];
    if (!identity || seen.has(identity)) continue;
    seen.add(identity);
    items.push(item);
  }
  const terms = query
    .toLocaleLowerCase()
    .split(/\s+/)
    .filter((term) => /[\p{L}\p{N}]/u.test(term));
  const numberQuery = normalizedSetNumber(query);
  const rank = (item: SetSummary): number => {
    if (!query) return 5;
    const title = item.title.toLocaleLowerCase();
    if (
      numberQuery
      && normalizedSetNumber(item.set_number) === numberQuery
    ) {
      return 0;
    }
    if (title === query.toLocaleLowerCase()) return 1;
    if (title.startsWith(query.toLocaleLowerCase())) return 2;
    if (terms.length && terms.every((term) => title.includes(term))) {
      return 3;
    }
    return 4;
  };
  return items.sort((left, right) => {
    const rankDifference = rank(left) - rank(right);
    if (rankDifference) return rankDifference;
    return left.set_number.localeCompare(right.set_number, undefined, {
      numeric: true,
      sensitivity: "base",
    });
  });
}

export default function App() {
  const [themes, setThemes] = useState<Theme[]>([]);
  const [subthemes, setSubthemes] = useState<Theme[]>([]);
  const [sets, setSets] = useState<SetSummary[]>([]);
  const [selectedTheme, setSelectedTheme] = useState<number | null>(null);
  const [selectedSubtheme, setSelectedSubtheme] = useState<number | null>(null);
  const [selectedSet, setSelectedSet] = useState<SetDetail | null>(null);
  const [booklet, setBooklet] = useState<ArchiveFile | null>(null);
  const [query, setQuery] = useState("");
  const [debouncedQuery, setDebouncedQuery] = useState("");
  const [viewMode, setViewMode] = useState<
    "all" | "favorites" | "recent" | "missing"
  >("all");
  const [status, setStatus] = useState<Status | null>(null);
  const [error, setError] = useState("");
  const [page, setPage] = useState(1);
  const [readerFocusMode, setReaderFocusMode] = useState(false);
  const readerRef = useRef<ReaderHandle>(null);
  const [stopping, setStopping] = useState(false);
  const [setsLoading, setSetsLoading] = useState(false);
  const [detailLoading, setDetailLoading] = useState(false);
  const [selectedSetId, setSelectedSetId] = useState<number | null>(null);
  const [selectedMissingSet, setSelectedMissingSet] =
    useState<SetSummary | null>(null);
  const [instructionDiscovery, setInstructionDiscovery] =
    useState<InstructionDiscoveryResult | null>(null);
  const [instructionDiscoveryLoading, setInstructionDiscoveryLoading] =
    useState(false);
  const [setTotal, setSetTotal] = useState(0);
  const [richMetadata, setRichMetadata] =
    useState<RichSetMetadata | null>(null);
  const [pdfStatistics, setPdfStatistics] =
    useState<PdfStatistics | null>(null);
  const [metadataLoading, setMetadataLoading] = useState(false);
  const [showRankings, setShowRankings] = useState(false);
  const [showDuplicateReview, setShowDuplicateReview] = useState(false);
  const setsRequest = useRef(0);
  const detailRequest = useRef(0);
  const themesRequest = useRef(0);
  const subthemesRequest = useRef(0);
  const restoreRequest = useRef(0);
  const discoveryRequest = useRef(0);
  const scanWasRunning = useRef<boolean | null>(null);
  const restoreAttempted = useRef(false);
  const toolsMenu = useRef<HTMLDetailsElement | null>(null);
  const searchInput = useRef<HTMLInputElement | null>(null);
  const themesContext = useRef({
    query: query.trim(),
    viewMode,
  });
  themesContext.current = {
    query: query.trim(),
    viewMode,
  };
  const selectedThemeItem = themes.find(
    (item) => item.id === selectedTheme,
  );
  const selectedSubthemeItem = subthemes.find(
    (item) => item.id === selectedSubtheme,
  );
  const selectedThemeLocalId = selectedThemeItem?.local_id;
  const selectedThemeCatalogId = selectedThemeItem?.catalog_id;
  const selectedSubthemeLocalId = selectedSubthemeItem?.local_id;
  const selectedSubthemeCatalogId = selectedSubthemeItem?.catalog_id;

  const applyViewerPanel = useCallback((panel: ViewerPanel) => {
    setShowRankings(panel === "rankings");
    setShowDuplicateReview(panel === "duplicates");
  }, []);

  const openViewerPanel = useCallback(
    (panel: Exclude<ViewerPanel, "browser">) => {
      window.history.pushState(
        { legoViewerPanel: panel } satisfies ViewerHistoryState,
        "",
      );
      applyViewerPanel(panel);
    },
    [applyViewerPanel],
  );

  const closeViewerPanel = useCallback(
    (panel: Exclude<ViewerPanel, "browser">) => {
      if (viewerPanelFromHistory(window.history.state) === panel) {
        window.history.back();
        return;
      }
      applyViewerPanel("browser");
    },
    [applyViewerPanel],
  );

  useEffect(() => {
    const initialPanel = viewerPanelFromHistory(window.history.state);
    if (window.history.state?.legoViewerPanel === undefined) {
      window.history.replaceState(
        { legoViewerPanel: initialPanel } satisfies ViewerHistoryState,
        "",
      );
    }
    applyViewerPanel(initialPanel);
    const handlePopState = (event: PopStateEvent) => {
      applyViewerPanel(viewerPanelFromHistory(event.state));
    };
    window.addEventListener("popstate", handlePopState);
    return () => window.removeEventListener("popstate", handlePopState);
  }, [applyViewerPanel]);

  const clearFilters = useCallback(() => {
    ++themesRequest.current;
    ++setsRequest.current;
    ++subthemesRequest.current;
    ++restoreRequest.current;
    themesContext.current = {
      ...themesContext.current,
      query: "",
    };
    setQuery("");
    setDebouncedQuery("");
    setSelectedTheme(null);
    setSelectedSubtheme(null);
    setSetsLoading(false);
  }, []);

  const changeQuery = useCallback((value: string) => {
    ++themesRequest.current;
    ++setsRequest.current;
    ++subthemesRequest.current;
    ++restoreRequest.current;
    themesContext.current = {
      ...themesContext.current,
      query: value.trim(),
    };
    setQuery(value);
    setSelectedTheme(null);
    setSelectedSubtheme(null);
    setSetsLoading(false);
    if (!value.trim()) {
      setDebouncedQuery("");
    }
  }, []);

  const loadThemes = useCallback(async () => {
    const expected = {
      query: debouncedQuery,
      viewMode,
    };
    if (
      themesContext.current.query !== expected.query
      || themesContext.current.viewMode !== expected.viewMode
    ) {
      return;
    }
    const requestId = ++themesRequest.current;
    const parameters = new URLSearchParams();
    if (debouncedQuery) {
      parameters.set("query", debouncedQuery);
    }
    const suffix = parameters.size > 0 ? `?${parameters}` : "";
    try {
      let items: Theme[];
      if (viewMode === "all") {
        const [local, catalog] = await Promise.allSettled([
          api<Theme[]>(`/api/themes${suffix}`),
          api<Theme[]>(`/api/completeness/themes${suffix}`),
        ]);
        if (local.status === "rejected") throw local.reason;
        if (catalog.status === "rejected") {
          setError(
            `Completeness catalog could not be added to All: ${String(
              catalog.reason,
            )}`,
          );
        }
        items = mergeCatalogThemes(
          local.value,
          catalog.status === "fulfilled" ? catalog.value : [],
          1_000_000,
        );
      } else {
        items = await api<Theme[]>(
          viewMode === "missing"
            ? `/api/completeness/themes${suffix}`
            : `/api/themes${suffix}`,
        );
      }
      if (
        requestId === themesRequest.current
        && themesContext.current.query === expected.query
        && themesContext.current.viewMode === expected.viewMode
      ) {
        setThemes(items);
      }
    } catch (value) {
      if (
        requestId === themesRequest.current
        && themesContext.current.query === expected.query
        && themesContext.current.viewMode === expected.viewMode
      ) {
        setError(String(value));
      }
    }
  }, [debouncedQuery, viewMode]);

  useEffect(() => {
    if (stopping) {
      return;
    }
    void loadThemes();
    const updateStatus = async () => {
      const next = await api<Status>("/api/status");
      setStatus(next);
      if (scanWasRunning.current === true && !next.scan.running) {
        await loadThemes();
      }
      scanWasRunning.current = next.scan.running;
    };
    void updateStatus().catch((value) => setError(String(value)));
    const timer = window.setInterval(() => {
      void updateStatus().catch((value) => setError(String(value)));
    }, 3000);
    return () => window.clearInterval(timer);
  }, [loadThemes, stopping]);

  useEffect(() => {
    const timer = window.setTimeout(() => setDebouncedQuery(query.trim()), 300);
    return () => window.clearTimeout(timer);
  }, [query]);

  useEffect(() => {
    const closeToolsMenu = (event: PointerEvent) => {
      const menu = toolsMenu.current;
      if (
        menu?.open
        && event.target instanceof Node
        && !menu.contains(event.target)
      ) {
        menu.open = false;
      }
    };
    document.addEventListener("pointerdown", closeToolsMenu);
    return () => document.removeEventListener("pointerdown", closeToolsMenu);
  }, []);

  useEffect(() => {
    const handleSearchKeyboard = (event: KeyboardEvent) => {
      if (event.ctrlKey && !event.altKey && !event.shiftKey && event.key === "f") {
        event.preventDefault();
        searchInput.current?.focus();
        searchInput.current?.select();
        return;
      }
      if (event.key === "Escape" && document.activeElement === searchInput.current) {
        event.preventDefault();
        clearFilters();
        searchInput.current?.focus();
      }
    };
    document.addEventListener("keydown", handleSearchKeyboard);
    return () => document.removeEventListener("keydown", handleSearchKeyboard);
  }, [clearFilters]);

  useEffect(() => {
    if (selectedTheme === null) {
      setSubthemes([]);
      return;
    }
    let active = true;
    const requestId = ++subthemesRequest.current;
    setSubthemes([]);
    const parameters = new URLSearchParams();
    if (debouncedQuery) {
      parameters.set("query", debouncedQuery);
    }
    const suffix =
      parameters.size > 0 ? `?${parameters}` : "";
    const request =
      viewMode === "all"
        ? Promise.allSettled([
            selectedThemeLocalId === undefined
              ? Promise.resolve([] as Theme[])
              : api<Theme[]>(
                  `/api/themes/${selectedThemeLocalId}/subthemes${suffix}`,
                ),
            selectedThemeCatalogId === undefined
              ? Promise.resolve([] as Theme[])
              : api<Theme[]>(
                  `/api/completeness/themes/${selectedThemeCatalogId}/subthemes${suffix}`,
                ),
          ]).then(([local, catalog]) => {
            if (local.status === "rejected") throw local.reason;
            if (catalog.status === "rejected") throw catalog.reason;
            return mergeCatalogThemes(
              local.value,
              catalog.value,
              2_000_000,
            );
          })
        : api<Theme[]>(
            viewMode === "missing"
              ? `/api/completeness/themes/${selectedTheme}/subthemes${suffix}`
              : `/api/themes/${selectedTheme}/subthemes${suffix}`,
          );
    void request
      .then((items) => {
        if (active && requestId === subthemesRequest.current) {
          setSubthemes(items);
        }
      })
      .catch((value) => {
        if (active && requestId === subthemesRequest.current) {
          setError(String(value));
        }
      });
    return () => {
      active = false;
    };
  }, [
    debouncedQuery,
    selectedTheme,
    selectedThemeCatalogId,
    selectedThemeLocalId,
    viewMode,
  ]);

  const loadSets = useCallback(async () => {
    const requestId = ++setsRequest.current;
    setSetsLoading(true);
    try {
      if (viewMode === "recent") {
        const recent = await api<
          Array<{
            id: number;
            set_number: string;
            title: string;
            open_count: number;
          }>
        >("/api/recent");
        if (requestId !== setsRequest.current) return;
        const items = recent.map((item) => ({
          ...item,
          theme: "",
          subtheme: "",
          favorite: 0,
          representative_image_id: null,
          booklet_count: 0,
          availability: "available" as const,
        }));
        setSets(items);
        setSetTotal(items.length);
        return;
      }
      if (viewMode === "missing") {
        const parameters = new URLSearchParams({ limit: "250" });
        if (selectedSubtheme !== null) {
          parameters.set("subtheme_id", String(selectedSubtheme));
        } else if (selectedTheme !== null) {
          parameters.set("theme_id", String(selectedTheme));
        }
        if (debouncedQuery) {
          parameters.set("query", debouncedQuery);
        }
        const result = await api<{ items: SetSummary[]; total: number }>(
          `/api/completeness/sets?${parameters}`,
        );
        if (requestId !== setsRequest.current) return;
        setSets(result.items);
        setSetTotal(result.total);
        return;
      }
      if (viewMode === "all") {
        const localParameters = new URLSearchParams({ limit: "250" });
        const catalogParameters = new URLSearchParams({ limit: "250" });
        if (selectedSubtheme !== null) {
          if (selectedSubthemeLocalId !== undefined) {
            localParameters.set(
              "theme_id",
              String(selectedSubthemeLocalId),
            );
          }
          if (selectedSubthemeCatalogId !== undefined) {
            catalogParameters.set(
              "subtheme_id",
              String(selectedSubthemeCatalogId),
            );
          }
        } else if (selectedTheme !== null) {
          if (selectedThemeLocalId !== undefined) {
            localParameters.set(
              "root_theme_id",
              String(selectedThemeLocalId),
            );
          }
          if (selectedThemeCatalogId !== undefined) {
            catalogParameters.set(
              "theme_id",
              String(selectedThemeCatalogId),
            );
          }
        }
        if (debouncedQuery) {
          localParameters.set("query", debouncedQuery);
          catalogParameters.set("query", debouncedQuery);
        }
        const localEnabled =
          selectedSubtheme !== null
            ? selectedSubthemeLocalId !== undefined
            : selectedTheme === null
              || selectedThemeLocalId !== undefined;
        const catalogEnabled =
          selectedSubtheme !== null
            ? selectedSubthemeCatalogId !== undefined
            : selectedTheme === null
              || selectedThemeCatalogId !== undefined;
        const [local, catalog] = await Promise.all([
          localEnabled
            ? api<{ items: SetSummary[]; total: number }>(
                `/api/sets?${localParameters}`,
              )
            : Promise.resolve({ items: [], total: 0 }),
          catalogEnabled
            ? api<{ items: SetSummary[]; total: number }>(
                `/api/completeness/sets?${catalogParameters}`,
              )
            : Promise.resolve({ items: [], total: 0 }),
        ]);
        if (requestId !== setsRequest.current) return;
        const items = mergeCatalogSets(
          local.items,
          catalog.items,
          debouncedQuery,
        );
        setSets(items);
        setSetTotal(local.total + catalog.total);
        return;
      }
      const parameters = new URLSearchParams({ limit: "250" });
      if (selectedSubtheme !== null) {
        parameters.set("theme_id", String(selectedSubtheme));
      } else if (selectedTheme !== null) {
        parameters.set("root_theme_id", String(selectedTheme));
      }
      if (debouncedQuery) {
        parameters.set("query", debouncedQuery);
      }
      if (viewMode === "favorites") {
        parameters.set("favorites", "true");
      }
      const result = await api<{ items: SetSummary[]; total: number }>(
        `/api/sets?${parameters}`,
      );
      if (requestId !== setsRequest.current) return;
      setSets(result.items);
      setSetTotal(result.total);
    } catch (value) {
      if (requestId === setsRequest.current) {
        setError(String(value));
      }
    } finally {
      if (requestId === setsRequest.current) setSetsLoading(false);
    }
  }, [
    debouncedQuery,
    selectedSubtheme,
    selectedSubthemeCatalogId,
    selectedSubthemeLocalId,
    selectedTheme,
    selectedThemeCatalogId,
    selectedThemeLocalId,
    viewMode,
  ]);

  useEffect(() => {
    void loadSets();
  }, [loadSets]);

  const openSet = async (
    item: SetSummary,
    ownsRequest: () => boolean = () => true,
  ) => {
    ++discoveryRequest.current;
    void api<void>("/api/ui/last-viewed-set", {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        set_number: item.set_number,
        view_mode:
          item.availability && item.availability !== "available"
            ? "missing"
            : "all",
      } satisfies LastViewedSet),
    }).catch((value) => {
      setError(`Could not save the last viewed set: ${String(value)}`);
    });
    if (item.availability && item.availability !== "available") {
      ++detailRequest.current;
      setSelectedSetId(item.id);
      setSelectedMissingSet(item);
      setInstructionDiscovery(null);
      setSelectedSet(null);
      setBooklet(null);
      setDetailLoading(false);
      setError("");
      return;
    }
    const requestId = ++detailRequest.current;
    setSelectedSetId(item.id);
    setSelectedMissingSet(null);
    setInstructionDiscovery(null);
    setDetailLoading(true);
    setError("");
    try {
      const detail = await api<SetDetail>(`/api/sets/${item.id}`);
      if (requestId !== detailRequest.current || !ownsRequest()) return;
      setSelectedSet(detail);
      const detailBooklets = detail.files.filter((file) => file.kind === "booklet");
      setBooklet(
        detailBooklets.find((file) => file.id === detail.last_booklet_id) ??
          detailBooklets[0] ??
          null,
      );
    } catch (value) {
      if (requestId === detailRequest.current && ownsRequest()) {
        setSelectedSet(null);
        setBooklet(null);
        setError(String(value));
      }
    } finally {
      if (requestId === detailRequest.current) setDetailLoading(false);
    }
  };

  useEffect(() => {
    if (restoreAttempted.current) return;
    restoreAttempted.current = true;
    const requestId = ++restoreRequest.current;
    const ownsRestore = () => requestId === restoreRequest.current;
    const findExact = (
      items: SetSummary[],
      setNumber: string,
    ) => items.find((item) => item.set_number === setNumber);
    const restore = async () => {
      const saved = await api<LastViewedSet | null>(
        "/api/ui/last-viewed-set",
      );
      if (!saved || !ownsRestore()) return;
      const encoded = encodeURIComponent(saved.set_number);
      let item: SetSummary | undefined;
      if (saved.view_mode === "missing") {
        const result = await api<{ items: SetSummary[] }>(
          `/api/completeness/sets?query=${encoded}&limit=20`,
        );
        if (!ownsRestore()) return;
        item = findExact(result.items, saved.set_number);
      }
      if (!item) {
        const result = await api<{ items: SetSummary[] }>(
          `/api/sets?query=${encoded}&limit=20`,
        );
        if (!ownsRestore()) return;
        item = findExact(result.items, saved.set_number);
      }
      if (!item && saved.view_mode !== "missing") {
        const result = await api<{ items: SetSummary[] }>(
          `/api/completeness/sets?query=${encoded}&limit=20`,
        );
        if (!ownsRestore()) return;
        item = findExact(result.items, saved.set_number);
      }
      if (!item || !ownsRestore()) return;
      const mode =
        item.availability && item.availability !== "available"
          ? "missing"
          : "all";
      setViewMode(mode);
      setThemes([]);
      setSubthemes([]);
      setSelectedTheme(null);
      setSelectedSubtheme(null);
      if (!ownsRestore()) return;
      await openSet(item, ownsRestore);
    };
    void restore().catch((value) => {
      if (ownsRestore()) {
        setError(`Could not restore the last viewed set: ${String(value)}`);
      }
    });
  }, []);

  const toggleFavorite = async () => {
    if (!selectedSet) return;
    await api(`/api/favorites/${selectedSet.id}`, {
      method: selectedSet.favorite ? "DELETE" : "PUT",
    });
    const favorite = selectedSet.favorite ? 0 : 1;
    setSelectedSet({ ...selectedSet, favorite });
    setSets((current) =>
      current.map((item) =>
        item.id === selectedSet.id ? { ...item, favorite } : item,
      ),
    );
  };

  const discoverInstructions = async () => {
    if (!selectedMissingSet) return;
    const selectedSetId = selectedMissingSet.id;
    const requestId = ++discoveryRequest.current;
    setInstructionDiscoveryLoading(true);
    setInstructionDiscovery(null);
    setError("");
    try {
      const result = await api<InstructionDiscoveryResult>(
        `/api/completeness/sets/${selectedMissingSet.id}/discover-instructions`,
        { method: "POST" },
      );
      if (
        requestId === discoveryRequest.current
        && selectedMissingSet.id === selectedSetId
      ) {
        setInstructionDiscovery(result);
      }
    } catch (value) {
      if (requestId === discoveryRequest.current) {
        setError(`Instruction search failed: ${String(value)}`);
      }
    } finally {
      if (requestId === discoveryRequest.current) {
        setInstructionDiscoveryLoading(false);
      }
    }
  };

  const images = useMemo(
    () => selectedSet?.files.filter((file) => file.kind === "image") ?? [],
    [selectedSet],
  );
  const booklets = useMemo(
    () => selectedSet?.files.filter((file) => file.kind === "booklet") ?? [],
    [selectedSet],
  );

  useEffect(() => {
    if (!booklet) setReaderFocusMode(false);
  }, [booklet]);

  useEffect(() => {
    const setNumber =
      selectedSet?.set_number ?? selectedMissingSet?.set_number ?? null;
    if (!setNumber || !status?.metadata.available) {
      setRichMetadata(null);
      setPdfStatistics(null);
      return;
    }
    let active = true;
    setMetadataLoading(true);
    setRichMetadata(null);
    const encoded = encodeURIComponent(setNumber);
    const summaryPath = selectedSet
      ? `/api/metadata/sets/${selectedSet.id}`
      : `/api/metadata/catalog-sets/${encoded}`;
    const requests: Promise<unknown>[] = [];
    if (!selectedSet || selectedSet.theme !== "Official Catalog") {
      requests.push(api<RichSetMetadata>(summaryPath).then((result) => {
        if (active) setRichMetadata(result);
      }));
    }
    if (selectedSet) {
      requests.push(
        api<PdfStatistics>(`/api/sets/${selectedSet.id}/pdf-stats`).then(
          (result) => {
            if (active) setPdfStatistics(result);
          },
        ),
      );
    } else {
      setPdfStatistics(null);
    }
    void Promise.allSettled(requests).then(() => {
      if (active) setMetadataLoading(false);
    });
    return () => {
      active = false;
    };
  }, [
    selectedMissingSet?.set_number,
    selectedSet,
    status?.metadata.available,
  ]);

  return (
    <div className="app-shell">
      <header>
        <div>
          <h1>LEGO Instruction Viewer</h1>
          <p>
            {status
              ? `${status.sets} sets, ${status.booklets} booklets, ${status.images} managed images across ${status.image_sets} sets${
                  status.completeness.available
                    ? `, ${status.completeness.missing_sets} missing instruction sets, ${status.completeness.catalog_review_sets} catalog entries to review`
                    : ""
                }`
              : "Loading catalog..."}
          </p>
        </div>
        <div className="header-actions">
          <details className="header-menu" ref={toolsMenu}>
            <summary>Tools</summary>
            <div>
              <button
                disabled={status?.scan.running}
                title="Rescan the complete archive and rebuild the viewer index."
                onClick={() => {
                  if (window.confirm("Start a complete archive reindex?")) {
                    void api("/api/system/reindex?full=true", {
                      method: "POST",
                    }).catch((value) => setError(String(value)));
                  }
                }}
              >
                Full reindex
              </button>
              <button
                disabled={status?.metadata_download.running}
                title="Download and import the latest catalog metadata."
                onClick={() => {
                  void api("/api/metadata/refresh", {
                    method: "POST",
                  }).catch((value) => setError(String(value)));
                }}
              >
                {status?.metadata_download.running
                  ? "Refreshing metadata..."
                  : "Refresh metadata"}
              </button>
              <button
                disabled={status?.pdf_metadata.running}
                title="Scan every instruction PDF to update booklet and page statistics."
                onClick={() => {
                  void api("/api/metadata/pdf-stats/scan", {
                    method: "POST",
                  }).catch((value) => setError(String(value)));
                }}
              >
                {status?.pdf_metadata.running
                  ? "Scanning PDF pages..."
                  : "Scan PDF pages"}
              </button>
              <button
                disabled={!status?.metadata.available}
                title="Compare sets by parts, age, release date, and instruction page counts."
                onClick={() => openViewerPanel("rankings")}
              >
                Browse rankings
              </button>
              <button
                title="Review similar managed images and record which image should be kept."
                onClick={(event) => {
                  event.currentTarget.closest("details")?.removeAttribute("open");
                  openViewerPanel("duplicates");
                }}
              >
                Review duplicate images
              </button>
              <a
                className="button-link"
                href="/api/system/export"
                title="Download a portable backup of favorites, history, notes, bookmarks, and review decisions."
              >
                Export state
              </a>
              <a
                className="button-link"
                href="/api/system/logs/latest"
                title="Download the latest viewer diagnostic log."
              >
                Download log
              </a>
              <label
                className="button-link"
                title="Restore viewer state from a previously exported JSON file."
              >
                Import state
                <input
                  type="file"
                  accept="application/json"
                  hidden
                  onChange={(event) => {
                    const file = event.target.files?.[0];
                    if (!file) return;
                    const form = new FormData();
                    form.append("file", file);
                    void api<{ imported: number }>("/api/system/import", {
                      method: "POST",
                      body: form,
                    })
                      .then((result) => {
                        window.alert(`Imported ${result.imported} state records.`);
                        return loadSets();
                      })
                      .catch((value) => setError(String(value)));
                    event.target.value = "";
                  }}
                />
              </label>
            </div>
          </details>
          <button
            className="danger"
            disabled={stopping}
            onClick={() => {
              setStopping(true);
              setError("");
              void api("/api/system/quit", { method: "POST" }).catch(() => {
                // The backend may close the connection after accepting shutdown.
              });
            }}
          >
            {stopping ? "Viewer stopped" : "Quit viewer"}
          </button>
        </div>
      </header>
      {stopping && (
        <div className="scan-banner">
          The viewer service has stopped. You can close this browser tab.
        </div>
      )}
      {status?.scan.running && (
        <div className="scan-banner">
          Indexing archive: {status.scan.sets} sets and {status.scan.files} files
        </div>
      )}
      {status?.metadata_download.running && (
        <div className="scan-banner">
          Refreshing metadata: {status.metadata_download.completed_files} of{" "}
          {status.metadata_download.total_files}
          {status.metadata_download.current_file
            ? ` (${status.metadata_download.current_file})`
            : ""}
        </div>
      )}
      {status?.pdf_metadata.running && (
        <div className="scan-banner">
          Scanning PDF pages: {status.pdf_metadata.completed} of{" "}
          {status.pdf_metadata.total}
          {status.pdf_metadata.current_file
            ? ` (${status.pdf_metadata.current_file})`
            : ""}
        </div>
      )}
      {status?.metadata_download.error && (
        <div className="error-panel">
          Metadata refresh error: {status.metadata_download.error}
        </div>
      )}
      {status?.scan.error && (
        <div className="error-panel">Index error: {status.scan.error}</div>
      )}
      {status?.pdf_metadata.error && (
        <div className="error-panel">
          PDF scan error: {status.pdf_metadata.error}
        </div>
      )}
      {status?.completeness.error && (
        <div className="error-panel">
          Completeness report error: {status.completeness.error}
        </div>
      )}
      {error && (
        <div className="error-panel">
          {error}
          <button onClick={() => setError("")}>Dismiss</button>
        </div>
      )}
      {showDuplicateReview ? (
        <DuplicateReview onClose={() => closeViewerPanel("duplicates")} />
      ) : (
      <main>
        <aside className="browser-panel">
          <div className="search-box">
            <input
              ref={searchInput}
              className="search"
              value={query}
              onChange={(event) => changeQuery(event.target.value)}
              placeholder="Search number, name, or theme"
              aria-label="Search number, name, theme, or subtheme"
            />
            {(query || selectedTheme !== null || selectedSubtheme !== null) && (
              <button onClick={clearFilters} aria-label="Clear filters">
                Clear filters
              </button>
            )}
          </div>
          {subthemes.length > 0 && (
            <>
              <h2>
                {formatCatalogLabel(
                  themes.find((theme) => theme.id === selectedTheme)?.name ?? "",
                )}
              </h2>
              <div className="list">
                <button
                  className={selectedSubtheme === null ? "selected" : ""}
                  aria-current={selectedSubtheme === null ? "true" : undefined}
                  onClick={() => {
                    if (selectedSubtheme === null) return;
                    ++setsRequest.current;
                    ++restoreRequest.current;
                    setSetsLoading(false);
                    setSelectedSubtheme(null);
                  }}
                >
                  <span>All subthemes</span>
                </button>
                {subthemes.map((theme) => (
                  <button
                    className={selectedSubtheme === theme.id ? "selected" : ""}
                    aria-current={
                      selectedSubtheme === theme.id ? "true" : undefined
                    }
                    key={theme.id}
                    onClick={() => {
                      if (selectedSubtheme === theme.id) return;
                      ++setsRequest.current;
                      ++restoreRequest.current;
                      setSetsLoading(false);
                      setSelectedSubtheme(theme.id);
                    }}
                  >
                    <span>{formatCatalogLabel(theme.name)}</span>
                    <small>{theme.set_count}</small>
                  </button>
                ))}
              </div>
            </>
          )}
          <h2>Themes</h2>
          <div className="list">
            {themes.map((theme) => (
              <button
                className={selectedTheme === theme.id ? "selected" : ""}
                aria-current={selectedTheme === theme.id ? "true" : undefined}
                key={theme.id}
                onClick={() => {
                  if (selectedTheme === theme.id) return;
                  ++setsRequest.current;
                  ++subthemesRequest.current;
                  ++restoreRequest.current;
                  setSetsLoading(false);
                  setSelectedTheme(theme.id);
                  setSelectedSubtheme(null);
                }}
              >
                <span>{formatCatalogLabel(theme.name)}</span>
                <small>{theme.set_count}</small>
              </button>
            ))}
          </div>
        </aside>
        <section className="sets-panel">
          <div className="set-view-heading">
            <div className="set-view-title">
              <h2>Sets</h2>
              <span className="result-count">
                <span className="sr-only" aria-live="polite">
                  {setsLoading
                    ? "Loading search results"
                    : `${setTotal} ${setTotal === 1 ? "result" : "results"}`}
                </span>
                {setsLoading
                  ? "Loading..."
                  : `${setTotal} ${setTotal === 1 ? "result" : "results"}`}
              </span>
            </div>
            <div className="set-view-modes">
              {(["all", "missing", "favorites", "recent"] as const).map((mode) => (
                <button
                  className={viewMode === mode ? "selected" : ""}
                  aria-pressed={viewMode === mode}
                  key={mode}
                  disabled={
                    mode === "missing" &&
                    status !== null &&
                    !status.completeness.available
                  }
                  onClick={() => {
                    ++detailRequest.current;
                    ++themesRequest.current;
                    ++setsRequest.current;
                    ++subthemesRequest.current;
                    ++restoreRequest.current;
                    setViewMode(mode);
                    if (mode === "recent") {
                      clearFilters();
                    }
                    themesContext.current = {
                      query: mode === "recent" ? "" : query.trim(),
                      viewMode: mode,
                    };
                    setThemes([]);
                    setSubthemes([]);
                    setSets([]);
                    setSelectedTheme(null);
                    setSelectedSubtheme(null);
                    setSelectedSet(null);
                    setSelectedMissingSet(null);
                    setSelectedSetId(null);
                    setBooklet(null);
                    setDetailLoading(false);
                    setSetsLoading(false);
                  }}
                >
                  {mode === "all"
                    ? "All"
                    : mode === "missing"
                      ? "Missing"
                      : mode === "favorites"
                      ? "Favorites"
                      : "Recent"}
                </button>
              ))}
            </div>
          </div>
          {setsLoading && sets.length === 0 && (
            <div className="empty-state">Loading sets...</div>
          )}
          {!setsLoading && sets.length === 0 && (
            <div className="empty-state">
              No sets match the current filters.
              <button
                onClick={() => {
                  clearFilters();
                }}
              >
                Clear filters
              </button>
            </div>
          )}
          <div className="set-grid" aria-busy={setsLoading}>
            {sets.map((item) => (
              <button
                className={`set-card ${
                  selectedSetId === item.id ? "selected" : ""
                } ${
                  item.availability && item.availability !== "available"
                    ? "missing"
                    : ""
                }`}
                aria-current={selectedSetId === item.id ? "true" : undefined}
                key={item.id}
                onClick={() => void openSet(item)}
              >
                {item.managed_image_available ? (
                  <img
                    src={`/api/media/sets/${encodeURIComponent(
                      item.set_number,
                    )}/representative`}
                    loading="lazy"
                    alt=""
                  />
                ) : item.representative_image_id ? (
                  <img
                    src={`/api/images/${item.representative_image_id}?thumbnail=true`}
                    loading="lazy"
                    alt=""
                  />
                ) : item.metadata_image_available ? (
                  <img
                    src={`/api/metadata/images/set/${encodeURIComponent(
                      item.set_number,
                    )}`}
                    loading="lazy"
                    alt=""
                  />
                ) : (
                  <div className="image-placeholder">
                    {item.availability && item.availability !== "available"
                      ? "Image needed"
                      : "Image needed"}
                  </div>
                )}
                <strong>{item.set_number}</strong>
                <span>{item.title}</span>
                <small>
                  {item.availability && item.availability !== "available"
                    ? item.availability === "catalog_review"
                    ? item.record_source === "lego_official_catalog"
                      ? "Official product: classification needed"
                      : "Catalog entry: review needed"
                      : item.record_source === "lego_official_catalog"
                      ? (item.official_instruction_count ?? 0) > 0
                        ? "Official instructions available"
                        : "Official set placeholder"
                    : "Missing locally"
                    : `${item.booklet_count} booklet${
                        item.booklet_count === 1 ? "" : "s"
                      }${item.favorite ? " | Favorite" : ""}`}
                </small>
              </button>
            ))}
          </div>
        </section>
        <section className="detail-panel">
          {showRankings ? (
            <Rankings onClose={() => closeViewerPanel("rankings")} />
          ) : detailLoading ? (
            <div className="empty-state">Loading set details...</div>
          ) : selectedMissingSet ? (
            <div className="missing-detail">
              <span className="availability-badge">
                {selectedMissingSet.availability === "catalog_review"
                  ? selectedMissingSet.record_source ===
                      "lego_official_catalog"
                    ? "Official product: classification needed"
                    : "Catalog entry: review needed"
                  : selectedMissingSet.record_source ===
                      "lego_official_catalog"
                    ? "Official catalog entry"
                  : "Missing locally"}
              </span>
              <h2>
                {selectedMissingSet.set_number}: {selectedMissingSet.title}
              </h2>
              <p>
                {formatCatalogLabel(selectedMissingSet.theme)} /{" "}
                {formatCatalogLabel(selectedMissingSet.subtheme)}
              </p>
              <dl>
                <div>
                  <dt>Year</dt>
                  <dd>{selectedMissingSet.year ?? "Unknown"}</dd>
                </div>
                <div>
                  <dt>Parts</dt>
                  <dd>{selectedMissingSet.num_parts ?? "Unknown"}</dd>
                </div>
                <div>
                  <dt>Catalog status</dt>
                  <dd>
                    {selectedMissingSet.availability === "catalog_review"
                      ? selectedMissingSet.record_source ===
                         "lego_official_catalog"
                        ? "Official LEGO product record awaiting confirmation that it is an instruction set"
                        : selectedMissingSet.availability_reason ===
                        "special_identifier"
                        ? "Known catalog set with a nonstandard set number"
                        : selectedMissingSet.availability_reason ===
                            "insufficient_part_count"
                          ? "Known catalog set with incomplete or minimal part metadata"
                          : "Known catalog entry awaiting instruction classification"
                      : selectedMissingSet.official_check_status === "no_pdf"
                      ? "No official PDF found in the previous check"
                      : selectedMissingSet.record_source ===
                          "lego_official_catalog"
                        ? `${selectedMissingSet.official_instruction_count ?? 0} official instruction file${
                            selectedMissingSet.official_instruction_count === 1
                              ? ""
                              : "s"
                          } available for backfill`
                      : "Not available in the local archive"}
                  </dd>
                </div>
              </dl>
              {selectedMissingSet.equivalent_set_numbers?.length ? (
                <p>
                  Equivalent catalog numbers:{" "}
                  {selectedMissingSet.equivalent_set_numbers.join(", ")}
                </p>
              ) : null}
              {selectedMissingSet.official_instruction_urls?.length ? (
                <div className="official-instruction-links">
                  <strong>Official LEGO instruction sources</strong>
                  {selectedMissingSet.official_instruction_urls.map(
                    (url, index) => (
                      <a
                        href={url}
                        key={url}
                        rel="noreferrer"
                        target="_blank"
                      >
                        Instruction file {index + 1}
                      </a>
                    ),
                  )}
                </div>
              ) : null}
              {selectedMissingSet.availability !== "catalog_review" ? (
                <div className="instruction-discovery">
                  <button
                    disabled={instructionDiscoveryLoading}
                    onClick={() => void discoverInstructions()}
                  >
                    {instructionDiscoveryLoading
                      ? "Searching public sources..."
                      : instructionDiscovery
                        ? "Search again"
                        : "Find instruction files"}
                  </button>
                  {instructionDiscovery?.sources.length ? (
                    <div className="instruction-discovery-result found">
                      <strong>
                        Found {instructionDiscovery.sources.length} instruction{" "}
                        {instructionDiscovery.sources.length === 1
                          ? "file"
                          : "files"}
                      </strong>
                      {instructionDiscovery.sources.map((source) => (
                        <div
                          className="instruction-source"
                          key={source.candidate_id}
                        >
                          {source.download_eligibility === "blocked" ? (
                            <span>
                              Blocked source: {source.label}:{" "}
                              {source.file_name}
                            </span>
                          ) : (
                            <a
                              href={source.url}
                              rel="noreferrer"
                              target="_blank"
                            >
                              {source.label}: {source.file_name}
                            </a>
                          )}
                          <small>
                            {source.provider_name} |{" "}
                            {source.source_kind.replaceAll("_", " ")} |{" "}
                            matched {source.matched_set_number}
                          </small>
                        </div>
                      ))}
                      <small>
                        The files were found online but were not downloaded or
                        added to the archive.
                      </small>
                      {instructionDiscovery.status === "partial" ? (
                        <small>
                          Search incomplete. Some sources could not be reached:{" "}
                          {instructionDiscovery.issues
                            .map(
                              (issue) =>
                                `${issue.provider_name}: ${issue.message}`,
                            )
                            .join("; ")}
                        </small>
                      ) : null}
                    </div>
                  ) : instructionDiscovery ? (
                    <div className="instruction-discovery-result not-found">
                      <strong>
                        {instructionDiscovery.status === "partial"
                          ? "Instruction search incomplete"
                          : "No instruction files found"}
                      </strong>
                      <span>
                        Checked{" "}
                        {instructionDiscovery.checked_sources.join(", ")}.
                      </span>
                      {instructionDiscovery.issues.length ? (
                        <small>
                          Some sources could not be reached:{" "}
                          {instructionDiscovery.issues
                            .map(
                              (issue) =>
                                `${issue.provider_name}: ${issue.message}`,
                            )
                            .join("; ")}
                        </small>
                      ) : null}
                    </div>
                  ) : null}
                  {instructionDiscovery?.manual_actions.length ? (
                    <div className="instruction-manual-sources">
                      <strong>Additional sources to check manually</strong>
                      {instructionDiscovery.manual_actions.map((action) => (
                        <div key={action.provider_id}>
                          {action.actionable ? (
                            <a
                              href={action.url}
                              rel="noreferrer"
                              target="_blank"
                            >
                              {action.label}
                            </a>
                          ) : (
                            <span>{action.label}</span>
                          )}
                          <small>{action.description}</small>
                        </div>
                      ))}
                    </div>
                  ) : null}
                </div>
              ) : null}
              <div className="missing-notice">
                This is a metadata-only catalog entry. It remains visible even
                though the viewer has no local instructions for it. No empty
                folder or placeholder PDF has been created.
              </div>
              <RichMetadataPanel
                metadata={richMetadata}
                mediaSetNumber={selectedMissingSet.set_number}
                loading={metadataLoading}
                pdfStatistics={null}
              />
            </div>
          ) : selectedSet ? (
            <>
              <div className="detail-heading">
                <div>
                  <h2>
                    {selectedSet.set_number}: {selectedSet.title}
                  </h2>
                  <p>
                    {formatCatalogLabel(selectedSet.theme)} /{" "}
                    {formatCatalogLabel(selectedSet.subtheme)}
                  </p>
                </div>
                <button onClick={() => void toggleFavorite()}>
                  {selectedSet.favorite ? "Remove favorite" : "Add favorite"}
                </button>
              </div>
              <RichMetadataPanel
                metadata={richMetadata}
                mediaSetNumber={selectedSet.set_number}
                loading={metadataLoading}
                pdfStatistics={pdfStatistics}
              />
              {images.length > 0 && (
                <div className="gallery">
                  {images.map((image) => (
                    <a
                      href={`/api/images/${image.id}`}
                      target="_blank"
                      rel="noreferrer"
                      key={image.id}
                    >
                      <img
                        src={`/api/images/${image.id}?thumbnail=true`}
                        loading="lazy"
                        alt={image.display_name}
                      />
                    </a>
                  ))}
                </div>
              )}
              {booklets.length > 0 ? (
                <>
                  <label className="booklet-picker">
                    Booklet
                    <select
                      value={booklet?.id ?? ""}
                      onChange={(event) =>
                        setBooklet(
                          booklets.find(
                            (item) => item.id === Number(event.target.value),
                          ) ?? null,
                        )
                      }
                    >
                      {booklets.map((item) => (
                        <option key={item.id} value={item.id}>
                          {item.display_name}
                        </option>
                      ))}
                    </select>
                  </label>
                  {booklet && (
                    <>
                      <PdfReader
                        key={booklet.id}
                        ref={readerRef}
                        booklet={booklet}
                        onPageChange={setPage}
                        bookletIndex={booklets.findIndex(
                          (item) => item.id === booklet.id,
                        )}
                        bookletCount={booklets.length}
                        onSelectBooklet={(index) => {
                          const next = booklets[index];
                          if (next) setBooklet(next);
                        }}
                        focusMode={readerFocusMode}
                        onFocusModeChange={setReaderFocusMode}
                      />
                      <Annotations
                        booklet={booklet}
                        page={page}
                        onGoToPage={(target) => readerRef.current?.goToPage(target)}
                      />
                    </>
                  )}
                </>
              ) : (
                <div className="empty-state">No PDF booklet is indexed for this set.</div>
              )}
            </>
          ) : (
            <div className="empty-state">
              Choose a set to view images and instruction booklets.
            </div>
          )}
        </section>
      </main>
      )}
    </div>
  );
}

type DuplicateFilter =
  | "all"
  | "unreviewed"
  | "reviewed"
  | DuplicateDecision;

function formatBytes(value: number): string {
  if (value < 1024) return `${value} B`;
  if (value < 1024 * 1024) return `${(value / 1024).toFixed(1)} KB`;
  return `${(value / (1024 * 1024)).toFixed(2)} MB`;
}

function formatCatalogLabel(value: string): string {
  return value.replaceAll("_", " ").replace(/\s+/g, " ").trim();
}

function DuplicateReview({ onClose }: { onClose: () => void }) {
  const [status, setStatus] = useState<DuplicateReviewStatus | null>(null);
  const [groups, setGroups] = useState<DuplicateGroup[]>([]);
  const [selectedGroupId, setSelectedGroupId] = useState<string | null>(null);
  const [selectedGroup, setSelectedGroup] = useState<DuplicateGroup | null>(
    null,
  );
  const [filter, setFilter] = useState<DuplicateFilter>("unreviewed");
  const [offset, setOffset] = useState(0);
  const [total, setTotal] = useState(0);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [pendingSelection, setPendingSelection] = useState<
    "first" | "last" | null
  >(null);
  const groupsRequest = useRef(0);
  const selectedGroupIdRef = useRef(selectedGroupId);
  selectedGroupIdRef.current = selectedGroupId;
  const limit = 25;

  const loadStatus = useCallback(async () => {
    setStatus(await api<DuplicateReviewStatus>("/api/duplicates/status"));
  }, []);

  const loadGroups = useCallback(async () => {
    const requestId = ++groupsRequest.current;
    setLoading(true);
    try {
      const result = await api<{
        items: DuplicateGroup[];
        total: number;
      }>(
        `/api/duplicates/groups?decision=${filter}&limit=${limit}&offset=${offset}`,
      );
      if (requestId !== groupsRequest.current) return null;
      setGroups(result.items);
      setTotal(result.total);
      return result.items;
    } finally {
      if (requestId === groupsRequest.current) setLoading(false);
    }
  }, [filter, offset]);

  useEffect(() => {
    void Promise.all([loadStatus(), loadGroups()]).catch((value) =>
      setError(String(value)),
    );
  }, [loadGroups, loadStatus]);

  useEffect(() => {
    if (pendingSelection && groups.length > 0) {
      setSelectedGroupId(
        pendingSelection === "first"
          ? groups[0].group_id
          : groups[groups.length - 1].group_id,
      );
      setPendingSelection(null);
      return;
    }
    if (
      selectedGroupId === null ||
      !groups.some((group) => group.group_id === selectedGroupId)
    ) {
      setSelectedGroupId(groups[0]?.group_id ?? null);
    }
  }, [groups, pendingSelection, selectedGroupId]);

  useEffect(() => {
    if (!selectedGroupId) {
      setSelectedGroup(null);
      return;
    }
    let active = true;
    setSelectedGroup(null);
    void api<DuplicateGroup>(
      `/api/duplicates/groups/${encodeURIComponent(selectedGroupId)}`,
    )
      .then((group) => {
        if (active) setSelectedGroup(group);
      })
      .catch((value) => {
        if (active) setError(String(value));
      });
    return () => {
      active = false;
    };
  }, [selectedGroupId]);

  const saveDecision = async (
    decision: DuplicateDecision,
    selectedSha256: string | null = null,
  ) => {
    if (!selectedGroup) return;
    setSaving(true);
    setError("");
    setNotice("");
    try {
      const groupId = selectedGroup.group_id;
      const selectedIndex = groups.findIndex(
        (group) => group.group_id === groupId,
      );
      const saved = await api<DuplicateGroup>(
        `/api/duplicates/groups/${encodeURIComponent(
          groupId,
        )}/decision`,
        {
          method: "PUT",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            decision,
            selected_sha256: selectedSha256,
          }),
        },
      );
      if (selectedGroupIdRef.current === groupId) {
        setSelectedGroup(saved);
      }
      const refreshed = await loadGroups();
      if (!refreshed || selectedGroupIdRef.current !== groupId) return;
      setNotice(
        "Decision saved. It will remain review-only until a separate deduplication proposal is generated and approved.",
      );
      const refreshedIndex = refreshed.findIndex(
        (group) => group.group_id === groupId,
      );
      if (refreshedIndex >= 0 && refreshedIndex < refreshed.length - 1) {
        setSelectedGroupId(refreshed[refreshedIndex + 1].group_id);
      } else if (refreshedIndex < 0 && refreshed.length > 0) {
        setSelectedGroupId(
          refreshed[Math.min(selectedIndex, refreshed.length - 1)].group_id,
        );
      } else if (offset + limit < total) {
        setPendingSelection("first");
        setOffset(offset + limit);
      }
      await loadStatus();
    } catch (value) {
      setError(String(value));
    } finally {
      setSaving(false);
    }
  };

  const clearDecision = async () => {
    if (!selectedGroup) return;
    setSaving(true);
    setNotice("");
    try {
      const groupId = selectedGroup.group_id;
      const selectedIndex = groups.findIndex(
        (group) => group.group_id === groupId,
      );
      await api(
        `/api/duplicates/groups/${encodeURIComponent(
          groupId,
        )}/decision`,
        { method: "DELETE" },
      );
      const refreshed = await api<DuplicateGroup>(
        `/api/duplicates/groups/${encodeURIComponent(groupId)}`,
      );
      if (selectedGroupIdRef.current === groupId) {
        setSelectedGroup(refreshed);
      }
      setNotice(
        refreshed.decision_source === "automatic"
          ? "Human override cleared. The automatic resolution choice is active again."
          : "Decision cleared.",
      );
      const refreshedGroups = await loadGroups();
      if (!refreshedGroups || selectedGroupIdRef.current !== groupId) return;
      if (!refreshedGroups.some((group) => group.group_id === groupId)) {
        setSelectedGroupId(
          refreshedGroups[
            Math.min(selectedIndex, refreshedGroups.length - 1)
          ]?.group_id ?? null,
        );
      }
      await loadStatus();
    } catch (value) {
      setError(String(value));
    } finally {
      setSaving(false);
    }
  };

  const moveSelection = async (direction: -1 | 1) => {
    if (!selectedGroupId || loading || saving) return;
    const selectedIndex = groups.findIndex(
      (group) => group.group_id === selectedGroupId,
    );
    const targetIndex = selectedIndex + direction;
    if (targetIndex >= 0 && targetIndex < groups.length) {
      setSelectedGroupId(groups[targetIndex].group_id);
      return;
    }
    if (direction < 0 && offset > 0) {
      setPendingSelection("last");
      ++groupsRequest.current;
      setOffset(Math.max(0, offset - limit));
      return;
    }
    if (direction > 0 && filter === "unreviewed") {
      const refreshed = await loadGroups();
      setSelectedGroupId(refreshed?.[0]?.group_id ?? null);
      return;
    }
    if (direction > 0 && offset + limit < total) {
      setPendingSelection("first");
      ++groupsRequest.current;
      setOffset(offset + limit);
    }
  };

  const selectedIndex = groups.findIndex(
    (group) => group.group_id === selectedGroupId,
  );
  const canMovePrevious = selectedIndex > 0 || offset > 0;
  const canMoveNext =
    selectedIndex >= 0 &&
    (selectedIndex < groups.length - 1 ||
      offset + limit < total ||
      (filter === "unreviewed" && (status?.unreviewed ?? 0) > 0));

  return (
    <main className="duplicate-review">
      <aside className="duplicate-groups">
        <div className="duplicate-heading">
          <div>
            <p className="eyebrow">Human review</p>
            <h2>Near-duplicate images</h2>
          </div>
          <button onClick={onClose}>Close</button>
        </div>
        {status?.available ? (
          <div className="duplicate-progress">
            <strong>
              {status.reviewed} of {status.total} reviewed
            </strong>
            <span>{status.unreviewed} remaining</span>
            {status.automatic > 0 && (
              <span>{status.automatic} automatically resolved</span>
            )}
          </div>
        ) : status ? (
          <div className="error-panel">
            {status.error ?? "The duplicate report is not available."}
          </div>
        ) : null}
        <label className="duplicate-filter">
          Show
          <select
            value={filter}
            disabled={saving}
            onChange={(event) => {
              if (saving) return;
              ++groupsRequest.current;
              setFilter(event.target.value as DuplicateFilter);
              setOffset(0);
            }}
          >
            <option value="unreviewed">Unreviewed</option>
            <option value="all">All groups</option>
            <option value="reviewed">Reviewed</option>
            <option value="keep">Keep selected</option>
            <option value="not_duplicates">Not duplicates</option>
            <option value="needs_review">Needs review</option>
          </select>
        </label>
        {error && <div className="error-panel">{error}</div>}
        <div className="duplicate-group-list" aria-busy={loading}>
          {groups.map((group) => (
            <button
              className={
                selectedGroupId === group.group_id ? "selected" : ""
              }
              key={group.group_id}
              disabled={saving}
              onClick={() => setSelectedGroupId(group.group_id)}
            >
              <span className="duplicate-thumbnails">
                {group.members.slice(0, 3).map((member) => (
                  <img
                    key={member.sha256}
                    src={`/api/duplicates/blobs/${member.sha256}`}
                    loading="lazy"
                    alt=""
                  />
                ))}
              </span>
              <span>
                <strong>{group.member_count ?? group.members.length} images</strong>
                <small>
                  {group.decision
                    ? `${group.decision.replace("_", " ")}${
                        group.decision_source === "automatic"
                          ? " (automatic)"
                          : ""
                      }`
                    : group.stale_decision
                      ? "Decision needs recheck"
                      : "Unreviewed"}
                </small>
              </span>
            </button>
          ))}
          {!loading && groups.length === 0 && (
            <div className="empty-state">No groups match this filter.</div>
          )}
        </div>
        <div className="duplicate-pagination">
          <button
            disabled={offset === 0 || saving}
            onClick={() => {
              if (saving) return;
              ++groupsRequest.current;
              setOffset(Math.max(0, offset - limit));
            }}
          >
            Previous
          </button>
          <span>
            {total === 0 ? 0 : offset + 1}-{Math.min(offset + limit, total)} of{" "}
            {total}
          </span>
          <button
            disabled={offset + limit >= total || saving}
            onClick={() => {
              if (saving) return;
              ++groupsRequest.current;
              setOffset(offset + limit);
            }}
          >
            Next
          </button>
        </div>
      </aside>
      <section className="duplicate-comparison">
        {!selectedGroup ? (
          <div className="empty-state">
            {loading ? "Loading comparison..." : "Choose a group to compare."}
          </div>
        ) : (
          <>
            <div className="duplicate-comparison-heading">
              <div>
                <p className="eyebrow">Group {selectedGroup.group_id}</p>
                <h2>Choose the image to keep</h2>
                <p>
                  This records your choice only. No image or association is
                  changed or deleted.
                </p>
                <p className="duplicate-processing-note">
                  Review choices do not modify media automatically. A separate
                  deduplication proposal must be generated and approved before
                  any media changes can occur.
                </p>
              </div>
              <div className="duplicate-secondary-actions">
                <button
                  disabled={saving}
                  onClick={() => void saveDecision("not_duplicates")}
                >
                  Not duplicates and next
                </button>
                <button
                  disabled={saving}
                  onClick={() => void saveDecision("needs_review")}
                >
                  Needs review and next
                </button>
                {selectedGroup.decision_source === "human" && (
                  <button disabled={saving} onClick={() => void clearDecision()}>
                    Clear decision
                  </button>
                )}
              </div>
            </div>
            <div className="duplicate-review-navigation">
              <button
                disabled={!canMovePrevious || saving}
                onClick={() => void moveSelection(-1)}
              >
                Previous group
              </button>
              <span>
                Group {selectedIndex >= 0 ? offset + selectedIndex + 1 : 0} of{" "}
                {total}
              </span>
              <button
                disabled={!canMoveNext || saving}
                onClick={() => void moveSelection(1)}
              >
                Next group
              </button>
            </div>
            {notice && <div className="duplicate-notice">{notice}</div>}
            {selectedGroup.decision_source === "automatic" && (
              <div className="duplicate-notice">
                Automatically reviewed: the selected image is the only option
                above{" "}
                {(
                  (selectedGroup.automatic_decision
                    ?.low_resolution_pixel_limit ?? 0) / 1_000_000
                ).toFixed(3)}{" "}
                MP, and every alternative has at most 1/
                {selectedGroup.automatic_decision?.minimum_pixel_ratio ?? 2} as
                many pixels.
              </div>
            )}
            {selectedGroup.stale_decision && (
              <div className="scan-banner">
                This group changed after the previous decision. Review it again.
              </div>
            )}
            <div className="duplicate-member-grid">
              {selectedGroup.members.map((member) => {
                const selected =
                  selectedGroup.decision === "keep" &&
                  selectedGroup.selected_sha256 === member.sha256;
                return (
                  <article
                    className={`duplicate-member ${selected ? "selected" : ""}`}
                    key={member.sha256}
                  >
                    <a
                      href={`/api/duplicates/blobs/${member.sha256}`}
                      target="_blank"
                      rel="noreferrer"
                    >
                      <img
                        src={`/api/duplicates/blobs/${member.sha256}`}
                        alt={`${member.width} by ${member.height} comparison`}
                      />
                    </a>
                    <div className="duplicate-member-title">
                      <strong>
                        {member.width} x {member.height}
                      </strong>
                      {member.recommended_canonical && (
                        <span>Analyzer recommendation</span>
                      )}
                    </div>
                    <dl>
                      <div>
                        <dt>File size</dt>
                        <dd>{formatBytes(member.file_size)}</dd>
                      </div>
                      <div>
                        <dt>Pixels</dt>
                        <dd>
                          {(
                            (member.width * member.height) /
                            1_000_000
                          ).toFixed(2)}{" "}
                          MP
                        </dd>
                      </div>
                      <div>
                        <dt>Source</dt>
                        <dd>{member.source_kinds ?? "Unknown"}</dd>
                      </div>
                      <div>
                        <dt>Transparency</dt>
                        <dd>
                          {member.alpha_coverage
                            ? `${(member.alpha_coverage * 100).toFixed(1)}%`
                            : "Opaque"}
                        </dd>
                      </div>
                    </dl>
                    {member.associations?.length ? (
                      <div className="duplicate-associations">
                        <strong>Used by sets</strong>
                        <span>
                          {member.associations
                            .map((item) => item.set_number)
                            .join(", ")}
                        </span>
                      </div>
                    ) : null}
                    <button
                      className={selected ? "keep-selected" : ""}
                      disabled={saving}
                      onClick={() =>
                        void saveDecision("keep", member.sha256)
                      }
                    >
                      {selected ? "Selected to keep" : "Keep and go next"}
                    </button>
                  </article>
                );
              })}
            </div>
          </>
        )}
      </section>
    </main>
  );
}

function RichMetadataPanel({
  metadata,
  mediaSetNumber,
  loading,
  pdfStatistics,
}: {
  metadata: RichSetMetadata | null;
  mediaSetNumber: string;
  loading: boolean;
  pdfStatistics: PdfStatistics | null;
}) {
  const [parts, setParts] = useState<InventoryPart[]>([]);
  const [partsTotal, setPartsTotal] = useState(0);
  const [partsLoading, setPartsLoading] = useState(false);
  const [showParts, setShowParts] = useState(false);
  const [gallery, setGallery] = useState<
    Array<{ index: number; source: string; label: string }>
  >([]);
  const [managedMedia, setManagedMedia] = useState<
    Array<{ id: number; role: string; label: string }>
  >([]);
  const [galleryLoading, setGalleryLoading] = useState(false);
  const [lightbox, setLightbox] = useState<{
    items: Array<{ src: string; label: string }>;
    index: number;
  } | null>(null);
  const managedMediaScroller = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    setParts([]);
    setPartsTotal(0);
    setShowParts(false);
    setGallery([]);
    setManagedMedia([]);
    setLightbox(null);
    const managedSetNumber = mediaSetNumber || metadata?.set_num;
    if (managedSetNumber) {
      let active = true;
      void api<Array<{ id: number; role: string; label: string }>>(
        `/api/media/sets/${encodeURIComponent(managedSetNumber)}`,
      )
        .then((images) => {
          if (active) setManagedMedia(images);
        })
        .catch(() => {
          if (active) setManagedMedia([]);
        });
      return () => {
        active = false;
      };
    }
    return undefined;
  }, [mediaSetNumber, metadata?.set_num]);

  useEffect(() => {
    if (!lightbox) return undefined;
    const previousOverflow = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    const move = (offset: number) => {
      setLightbox((current) =>
        current
          ? {
              ...current,
              index:
                (current.index + offset + current.items.length) %
                current.items.length,
            }
          : null,
      );
    };
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") setLightbox(null);
      else if (event.key === "ArrowLeft") move(-1);
      else if (event.key === "ArrowRight") move(1);
    };
    document.addEventListener("keydown", onKeyDown);
    return () => {
      document.body.style.overflow = previousOverflow;
      document.removeEventListener("keydown", onKeyDown);
    };
  }, [lightbox]);

  if (loading && !metadata) {
    return <div className="metadata-loading">Loading rich metadata...</div>;
  }
  if (!metadata) return null;

  const loadParts = async () => {
    setShowParts(true);
    if (parts.length > 0 || partsLoading) return;
    setPartsLoading(true);
    try {
      const result = await api<{ items: InventoryPart[]; total: number }>(
        `/api/metadata/catalog-sets/${encodeURIComponent(
          metadata.set_num,
        )}/parts?limit=250`,
      );
      setParts(result.items);
      setPartsTotal(result.total);
    } finally {
      setPartsLoading(false);
    }
  };

  const scrollManagedMedia = (direction: -1 | 1) => {
    const scroller = managedMediaScroller.current;
    if (!scroller) return;
    scroller.scrollBy({
      behavior: "smooth",
      left: direction * Math.max(scroller.clientWidth * 0.8, 240),
    });
  };

  return (
    <section className="rich-metadata">
      <div className="metadata-title">
        <div>
          <p className="eyebrow">Rebrickable catalog metadata</p>
          <h3>
            {metadata.year} catalog profile
          </h3>
        </div>
        {metadata.img_url && (
          <img
            src={`/api/metadata/images/set/${encodeURIComponent(
              metadata.set_num,
            )}`}
            alt=""
            loading="lazy"
          />
        )}
      </div>
      <dl className="metadata-stats">
        <div>
          <dt>Catalog parts</dt>
          <dd>{metadata.num_parts.toLocaleString()}</dd>
        </div>
        <div>
          <dt>Unique part/color pairs</dt>
          <dd>{metadata.inventory?.unique_parts.toLocaleString() ?? "Unknown"}</dd>
        </div>
        <div>
          <dt>Colors</dt>
          <dd>{metadata.inventory?.color_count ?? "Unknown"}</dd>
        </div>
        <div>
          <dt>Minifigures</dt>
          <dd>
            {metadata.minifigures.reduce(
              (total, figure) => total + figure.quantity,
              0,
            )}
          </dd>
        </div>
        {pdfStatistics && (
          <>
            <div>
              <dt>Instruction pages</dt>
              <dd>{pdfStatistics.total_pages.toLocaleString()}</dd>
            </div>
            <div>
              <dt>Booklets</dt>
              <dd>{pdfStatistics.booklet_count}</dd>
            </div>
          </>
        )}
      </dl>
      {managedMedia.length > 0 && (
        <div className="managed-media-section">
          <div className="managed-media-heading">
            <h3>Set images</h3>
            <span>{managedMedia.length}</span>
          </div>
          <div className="managed-media-carousel">
            <button
              type="button"
              className="managed-media-arrow"
              aria-label="Scroll set images left"
              disabled={managedMedia.length < 2}
              onClick={() => scrollManagedMedia(-1)}
            >
              {"<"}
            </button>
            <div
              className="managed-media-strip"
              ref={managedMediaScroller}
            >
              {managedMedia.map((image, index) => (
                <figure key={image.id}>
                  <button
                    type="button"
                    aria-label={`View ${image.label} larger`}
                    onClick={() =>
                      setLightbox({
                        index,
                        items: managedMedia.map((item) => ({
                          src: `/api/media/assets/${item.id}`,
                          label: item.label,
                        })),
                      })
                    }
                  >
                    <img
                      src={`/api/media/assets/${image.id}`}
                      loading="lazy"
                      alt={image.label}
                    />
                  </button>
                </figure>
              ))}
            </div>
            <button
              type="button"
              className="managed-media-arrow"
              aria-label="Scroll set images right"
              disabled={managedMedia.length < 2}
              onClick={() => scrollManagedMedia(1)}
            >
              {">"}
            </button>
          </div>
        </div>
      )}
      {metadata.palette.length > 0 && (
        <div>
          <h3>Color palette</h3>
          <div className="color-palette">
            {metadata.palette.map((color) => (
              <div key={color.id} title={`${color.name}: ${color.quantity}`}>
                <span style={{ backgroundColor: `#${color.rgb}` }} />
                <small>{color.name}</small>
              </div>
            ))}
          </div>
        </div>
      )}
      {metadata.minifigures.length > 0 && (
        <details className="metadata-section">
          <summary>
            Minifigures ({metadata.minifigures.length} unique)
          </summary>
          <div className="minifigure-grid">
            {metadata.minifigures.map((figure) => (
              <article key={figure.fig_num}>
                <img
                  src={`/api/metadata/images/minifig/${encodeURIComponent(
                    figure.fig_num,
                  )}`}
                  alt=""
                  loading="lazy"
                />
                <div>
                  <strong>{figure.name}</strong>
                  <small>
                    {figure.fig_num} | Quantity {figure.quantity}
                  </small>
                </div>
              </article>
            ))}
          </div>
        </details>
      )}
      <details
        className="metadata-section"
        open={showParts}
        onToggle={(event) => {
          if (event.currentTarget.open) void loadParts();
          else setShowParts(false);
        }}
      >
        <summary>
          Complete parts inventory
          {partsTotal > 0 ? ` (${partsTotal} entries)` : ""}
        </summary>
        {partsLoading ? (
          <div className="metadata-loading">Loading parts inventory...</div>
        ) : (
          <div className="parts-grid">
            {parts.map((part) => (
              <article key={`${part.part_num}-${part.color_id}-${part.is_spare}`}>
                <img
                  src={`/api/metadata/images/part/${encodeURIComponent(
                    part.part_num,
                  )}?color_id=${part.color_id}`}
                  alt=""
                  loading="lazy"
                />
                <div>
                  <strong>{part.name}</strong>
                  <small>
                    {part.part_num} | {part.color_name} | Qty {part.quantity}
                    {part.is_spare ? " | Spare" : ""}
                  </small>
                </div>
              </article>
            ))}
            {partsTotal > parts.length && (
              <p className="metadata-note">
                Showing the first {parts.length} of {partsTotal} entries.
              </p>
            )}
          </div>
        )}
      </details>
      <details
        className="metadata-section"
        onToggle={(event) => {
          if (
            !event.currentTarget.open
            || gallery.length > 0
            || galleryLoading
          ) {
            return;
          }
          setGalleryLoading(true);
          void api<
            Array<{ index: number; source: string; label: string }>
          >(
            `/api/metadata/catalog-sets/${encodeURIComponent(
              metadata.set_num,
            )}/gallery`,
          )
            .then(setGallery)
            .finally(() => setGalleryLoading(false));
        }}
      >
        <summary>Additional catalog images</summary>
        {galleryLoading ? (
          <div className="metadata-loading">Finding public images...</div>
        ) : gallery.length > 0 ? (
          <div className="catalog-gallery">
            {gallery.map((image, index) => (
              <figure key={`${image.source}-${image.index}`}>
                <button
                  type="button"
                  aria-label={`View ${image.label} larger`}
                  onClick={() =>
                    setLightbox({
                      index,
                      items: gallery.map((item) => ({
                        src: `/api/metadata/catalog-sets/${encodeURIComponent(
                          metadata.set_num,
                        )}/gallery/${item.index}`,
                        label: item.label,
                      })),
                    })
                  }
                >
                  <img
                    src={`/api/metadata/catalog-sets/${encodeURIComponent(
                      metadata.set_num,
                    )}/gallery/${image.index}`}
                    loading="lazy"
                    alt={image.label}
                  />
                </button>
                <figcaption>{image.source.replace("_", " ")}</figcaption>
              </figure>
            ))}
          </div>
        ) : (
          <p className="metadata-note">
            No additional real images were found in the permitted public
            sources. This set remains flagged for image research.
          </p>
        )}
      </details>
      {lightbox && (
        <div
          className="image-lightbox"
          role="dialog"
          aria-modal="true"
          aria-label="Image viewer"
          onClick={(event) => {
            if (event.target === event.currentTarget) setLightbox(null);
          }}
        >
          <div className="image-lightbox-panel">
            <div className="image-lightbox-toolbar">
              <strong>{lightbox.items[lightbox.index].label}</strong>
              <span>
                {lightbox.index + 1} of {lightbox.items.length}
              </span>
              <button type="button" onClick={() => setLightbox(null)}>
                Close image viewer
              </button>
            </div>
            <img
              src={lightbox.items[lightbox.index].src}
              alt={lightbox.items[lightbox.index].label}
            />
            {lightbox.items.length > 1 && (
              <div className="image-lightbox-navigation">
                <button
                  type="button"
                  onClick={() =>
                    setLightbox((current) =>
                      current
                        ? {
                            ...current,
                            index:
                              (current.index - 1 + current.items.length) %
                              current.items.length,
                          }
                        : null,
                    )
                  }
                >
                  Previous image
                </button>
                <button
                  type="button"
                  onClick={() =>
                    setLightbox((current) =>
                      current
                        ? {
                            ...current,
                            index: (current.index + 1) % current.items.length,
                          }
                        : null,
                    )
                  }
                >
                  Next image
                </button>
              </div>
            )}
          </div>
        </div>
      )}
    </section>
  );
}

function Rankings({ onClose }: { onClose: () => void }) {
  const [ranking, setRanking] = useState("largest");
  const [items, setItems] = useState<MetadataRanking[]>([]);
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    let active = true;
    setLoading(true);
    void api<MetadataRanking[]>(`/api/metadata/rankings/${ranking}?limit=50`)
      .then((result) => {
        if (active) setItems(result);
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    return () => {
      active = false;
    };
  }, [ranking]);

  return (
    <section className="rankings">
      <div className="detail-heading">
        <div>
          <p className="eyebrow">Catalog explorer</p>
          <h2>LEGO set rankings</h2>
        </div>
        <button onClick={onClose}>Close rankings</button>
      </div>
      <div className="ranking-tabs">
        {[
          ["largest", "Most parts"],
          ["oldest", "Oldest"],
          ["newest", "Newest"],
          ["pages", "Most instruction pages"],
        ].map(([value, label]) => (
          <button
            className={ranking === value ? "selected" : ""}
            key={value}
            onClick={() => setRanking(value)}
          >
            {label}
          </button>
        ))}
      </div>
      {loading ? (
        <div className="empty-state">Loading rankings...</div>
      ) : (
        <ol className="ranking-list">
          {items.map((item, index) => {
            const setNumber = item.set_num ?? item.set_number ?? "";
            return (
              <li key={`${setNumber}-${index}`}>
                {item.img_url ? (
                  <img
                    src={`/api/metadata/images/set/${encodeURIComponent(
                      setNumber,
                    )}`}
                    alt=""
                    loading="lazy"
                  />
                ) : (
                  <div className="image-placeholder">No image</div>
                )}
                <span className="rank-number">{index + 1}</span>
                <div>
                  <strong>
                    {setNumber}: {item.name ?? item.title}
                  </strong>
                  <small>
                    {ranking === "pages"
                      ? `${item.total_pages ?? 0} pages across ${
                          item.scanned_booklets ?? 0
                        } scanned booklets`
                      : `${item.year} | ${(
                          item.num_parts ?? 0
                        ).toLocaleString()} parts`}
                  </small>
                </div>
              </li>
            );
          })}
        </ol>
      )}
    </section>
  );
}

function Annotations({
  booklet,
  page,
  onGoToPage,
}: {
  booklet: ArchiveFile;
  page: number;
  onGoToPage: (page: number) => void;
}) {
  const [bookmarks, setBookmarks] = useState<Bookmark[]>([]);
  const [notes, setNotes] = useState<PageNote[]>([]);
  const [bookmarkLabel, setBookmarkLabel] = useState("");
  const [noteBody, setNoteBody] = useState("");
  const [editingBookmark, setEditingBookmark] = useState<{
    id: number;
    label: string;
  } | null>(null);
  const [editingNote, setEditingNote] = useState<{
    id: number;
    body: string;
  } | null>(null);
  const [error, setError] = useState("");

  const refresh = useCallback(async () => {
    const [nextBookmarks, nextNotes] = await Promise.all([
      api<Bookmark[]>(`/api/booklets/${booklet.id}/bookmarks`),
      api<PageNote[]>(`/api/booklets/${booklet.id}/notes`),
    ]);
    setBookmarks(nextBookmarks);
    setNotes(nextNotes);
  }, [booklet.id]);

  useEffect(() => {
    setEditingBookmark(null);
    setEditingNote(null);
    setError("");
    refresh().catch((value) => setError(String(value)));
  }, [refresh]);

  const run = async (action: () => Promise<unknown>) => {
    setError("");
    try {
      await action();
      await refresh();
    } catch (value) {
      setError(value instanceof Error ? value.message : String(value));
    }
  };

  const json = (method: string, body: unknown): RequestInit => ({
    method,
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });

  const addBookmark = () =>
    run(async () => {
      await api(
        `/api/booklets/${booklet.id}/bookmarks`,
        json("POST", {
          page_number: page,
          label: bookmarkLabel.trim() || `Page ${page}`,
        }),
      );
      setBookmarkLabel("");
    });

  const saveBookmark = (item: Bookmark) => {
    const label = editingBookmark?.label.trim();
    if (!label) return;
    void run(async () => {
      await api(
        `/api/bookmarks/${item.id}`,
        json("PUT", { page_number: item.page_number, label }),
      );
      setEditingBookmark(null);
    });
  };

  const saveNote = (item: PageNote) => {
    const body = editingNote?.body.trim();
    if (!body) return;
    void run(async () => {
      await api(
        `/api/notes/${item.id}`,
        json("PUT", { page_number: item.page_number, body }),
      );
      setEditingNote(null);
    });
  };

  const pageLink = (target: number, label: string) => (
    <button
      type="button"
      className="annotation-page"
      aria-current={target === page ? "true" : undefined}
      title={`Go to page ${target}`}
      onClick={() => onGoToPage(target)}
    >
      {label}
    </button>
  );

  return (
    <section className="annotations">
      {error && (
        <div className="annotations-error" role="alert">
          {error}
        </div>
      )}
      <div>
        <h3>Bookmarks</h3>
        <form
          className="annotation-add"
          onSubmit={(event) => {
            event.preventDefault();
            void addBookmark();
          }}
        >
          <input
            value={bookmarkLabel}
            maxLength={200}
            onChange={(event) => setBookmarkLabel(event.target.value)}
            placeholder={`Label (default: Page ${page})`}
            aria-label="Bookmark label"
          />
          <button type="submit">Add bookmark for page {page}</button>
        </form>
        {bookmarks.length === 0 ? (
          <p className="annotation-empty">No bookmarks in this booklet yet.</p>
        ) : (
          <ul>
            {bookmarks.map((item) => (
              <li
                key={item.id}
                className={item.page_number === page ? "is-current" : undefined}
              >
                {editingBookmark?.id === item.id ? (
                  <form
                    className="annotation-edit"
                    onSubmit={(event) => {
                      event.preventDefault();
                      saveBookmark(item);
                    }}
                  >
                    <input
                      autoFocus
                      value={editingBookmark.label}
                      maxLength={200}
                      aria-label={`Rename bookmark on page ${item.page_number}`}
                      onChange={(event) =>
                        setEditingBookmark({ id: item.id, label: event.target.value })
                      }
                      onKeyDown={(event) => {
                        if (event.key === "Escape") setEditingBookmark(null);
                      }}
                    />
                    <button type="submit" disabled={!editingBookmark.label.trim()}>
                      Save
                    </button>
                    <button type="button" onClick={() => setEditingBookmark(null)}>
                      Cancel
                    </button>
                  </form>
                ) : (
                  <>
                    {pageLink(
                      item.page_number,
                      `Page ${item.page_number}: ${item.label}`,
                    )}
                    <button
                      type="button"
                      onClick={() =>
                        setEditingBookmark({ id: item.id, label: item.label })
                      }
                    >
                      Rename
                    </button>
                    <button
                      type="button"
                      onClick={() =>
                        void run(() =>
                          api(`/api/bookmarks/${item.id}`, { method: "DELETE" }),
                        )
                      }
                    >
                      Delete
                    </button>
                  </>
                )}
              </li>
            ))}
          </ul>
        )}
      </div>
      <div>
        <h3>Page notes</h3>
        <textarea
          value={noteBody}
          onChange={(event) => setNoteBody(event.target.value)}
          placeholder={`Write a note for page ${page}`}
          aria-label={`Note for page ${page}`}
        />
        <button
          disabled={!noteBody.trim()}
          onClick={() =>
            void run(async () => {
              await api(
                `/api/booklets/${booklet.id}/notes`,
                json("POST", { page_number: page, body: noteBody.trim() }),
              );
              setNoteBody("");
            })
          }
        >
          Save note
        </button>
        {notes.length === 0 ? (
          <p className="annotation-empty">No notes in this booklet yet.</p>
        ) : (
          <ul>
            {notes.map((item) => (
              <li
                key={item.id}
                className={item.page_number === page ? "is-current" : undefined}
              >
                {pageLink(item.page_number, `Page ${item.page_number}`)}
                {editingNote?.id === item.id ? (
                  <div className="annotation-edit">
                    <textarea
                      autoFocus
                      value={editingNote.body}
                      aria-label={`Edit note on page ${item.page_number}`}
                      onChange={(event) =>
                        setEditingNote({ id: item.id, body: event.target.value })
                      }
                      onKeyDown={(event) => {
                        if (event.key === "Escape") setEditingNote(null);
                      }}
                    />
                    <button
                      type="button"
                      disabled={!editingNote.body.trim()}
                      onClick={() => saveNote(item)}
                    >
                      Save
                    </button>
                    <button type="button" onClick={() => setEditingNote(null)}>
                      Cancel
                    </button>
                  </div>
                ) : (
                  <>
                    <p>{item.body}</p>
                    <button
                      type="button"
                      onClick={() => setEditingNote({ id: item.id, body: item.body })}
                    >
                      Edit
                    </button>
                    <button
                      type="button"
                      onClick={() =>
                        void run(() =>
                          api(`/api/notes/${item.id}`, { method: "DELETE" }),
                        )
                      }
                    >
                      Delete
                    </button>
                  </>
                )}
              </li>
            ))}
          </ul>
        )}
      </div>
    </section>
  );
}
