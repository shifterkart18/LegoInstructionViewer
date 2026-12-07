export async function api<T>(
  path: string,
  init?: RequestInit,
): Promise<T> {
  let response: Response;
  try {
    response = await fetch(path, init);
  } catch (error) {
    reportClientError(
      error instanceof Error ? error.message : String(error),
      `${init?.method ?? "GET"} ${path}`,
    );
    throw error;
  }
  if (!response.ok) {
    const body = await response.json().catch(() => ({ detail: response.statusText }));
    throw new Error(body.detail ?? `Request failed: ${response.status}`);
  }
  if (response.status === 204) {
    return undefined as T;
  }
  return response.json() as Promise<T>;
}

export function reportClientError(message: string, context: string): void {
  const body = JSON.stringify({ message, context });
  if (navigator.sendBeacon) {
    navigator.sendBeacon(
      "/api/diagnostics/client-error",
      new Blob([body], { type: "application/json" }),
    );
    return;
  }
  void fetch("/api/diagnostics/client-error", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body,
    keepalive: true,
  }).catch(() => undefined);
}

export interface Theme {
  id: number;
  name: string;
  set_count: number;
  local_id?: number;
  catalog_id?: number;
}

export interface SetSummary {
  id: number;
  set_number: string;
  title: string;
  theme: string;
  subtheme: string;
  favorite: number;
  representative_image_id: number | null;
  booklet_count: number;
  availability?:
    | "available"
    | "download_available"
    | "folder_only"
    | "missing"
    | "catalog_review";
  availability_reason?: string;
  official_check_status?: string;
  year?: number | null;
  num_parts?: number | null;
  equivalent_set_numbers?: string[];
  record_source?: string | null;
  official_classification?: "set" | "needs_review" | "non_set";
  official_classification_confidence?: "high" | "low";
  official_classification_evidence?: string[];
  official_themes?: string[];
  official_instruction_count?: number;
  official_instruction_urls?: string[];
  official_image_urls?: string[];
  metadata_image_available?: boolean;
  managed_image_available?: boolean;
}

export interface ArchiveFile {
  id: number;
  kind: "booklet" | "image" | "other";
  display_name: string;
  size_bytes: number;
  revision: string;
}

export interface SetDetail extends SetSummary {
  rel_dir: string;
  files: ArchiveFile[];
  last_booklet_id?: number | null;
}

export interface InstructionDiscoveryResult {
  set_number: string;
  status: "found" | "partial" | "not_found";
  sources: Array<{
    candidate_id: string;
    source: "lego_public_cdn" | "internet_archive";
    provider_id: string;
    provider_name: string;
    source_kind:
      | "official"
      | "indexed_official"
      | "archival_scan"
      | "fan_scan"
      | "reconstructed"
      | "manual_search";
    automation:
      | "automatic_metadata"
      | "confirmation_required"
      | "manual_only";
    download_eligibility: "confirmable" | "manual_only" | "blocked";
    matched_set_number: string;
    confidence_reasons: string[];
    label: string;
    file_name: string;
    url: string;
    declared_size: number;
    discovery_source: string;
  }>;
  manual_actions: Array<{
    provider_id: string;
    provider_name: string;
    source_kind:
      | "official"
      | "indexed_official"
      | "archival_scan"
      | "fan_scan"
      | "reconstructed"
      | "manual_search";
    automation: "manual_only";
    label: string;
    url: string;
    description: string;
    actionable: boolean;
  }>;
  checked_sources: string[];
  checked_at: string;
  issues: Array<{
    provider_id: string;
    provider_name: string;
    matched_set_number: string;
    code:
      | "timeout"
      | "rate_limited"
      | "unavailable"
      | "invalid_response";
    message: string;
    retryable: boolean;
  }>;
  errors: string[];
  cached: boolean;
}

export interface LastViewedSet {
  set_number: string;
  view_mode: "all" | "missing";
}

export interface ReadingState {
  page_number: number;
  scale_value: string;
  scroll_left: number;
  scroll_top: number;
  rotation: number;
  file_revision: string;
}

export interface Bookmark {
  id: number;
  page_number: number;
  label: string;
}

export interface PageNote {
  id: number;
  page_number: number;
  body: string;
}

export interface RichSetMetadata {
  set_num: string;
  name: string;
  year: number;
  num_parts: number;
  img_url: string | null;
  inventory_id: number | null;
  version: number | null;
  theme_path: Array<{ id: number; name: string }>;
  inventory: {
    unique_parts: number;
    total_parts: number;
    color_count: number;
    spare_parts: number;
  } | null;
  palette: Array<{
    id: number;
    name: string;
    rgb: string;
    is_trans: number;
    quantity: number;
  }>;
  minifigures: Array<{
    fig_num: string;
    name: string;
    num_parts: number;
    img_url: string | null;
    quantity: number;
  }>;
}

export interface InventoryPart {
  part_num: string;
  name: string;
  category: string;
  color_id: number;
  color_name: string;
  rgb: string;
  is_trans: number;
  quantity: number;
  is_spare: number;
  img_url: string | null;
}

export interface PdfStatistics {
  booklet_count: number;
  total_pages: number;
  average_pages: number | null;
  errors: number;
  booklets: Array<{
    booklet_id: number;
    display_name: string;
    revision: string;
    page_count: number | null;
    scanned_at: string | null;
    error: string | null;
  }>;
}

export interface MetadataRanking {
  id?: number;
  set_num?: string;
  set_number?: string;
  name?: string;
  title?: string;
  year?: number;
  num_parts?: number;
  img_url?: string | null;
  scanned_booklets?: number;
  total_pages?: number;
}

export type DuplicateDecision =
  | "keep"
  | "not_duplicates"
  | "needs_review";

export interface DuplicateReviewStatus {
  available: boolean;
  error: string | null;
  total: number;
  reviewed: number;
  unreviewed: number;
  keep: number;
  not_duplicates: number;
  needs_review: number;
  stale: number;
  automatic: number;
  accepted_pairs?: number;
}

export interface DuplicateAssociation {
  set_number: string;
  role: string;
  label: string;
  source_kind: string;
}

export interface DuplicateMember {
  sha256: string;
  width: number;
  height: number;
  file_size: number;
  recommended_canonical: boolean;
  source_kinds?: string;
  source_priority?: number;
  effective_detail?: number;
  compression_artifacts?: number;
  alpha_coverage?: number;
  associations?: DuplicateAssociation[];
}

export interface DuplicateGroup {
  group_id: string;
  canonical_sha256: string;
  group_fingerprint: string;
  member_count?: number;
  members: DuplicateMember[];
  evidence?: Array<{
    classification: string;
    horizontal_dhash_distance: number;
    vertical_dhash_distance: number;
    color_distance: number;
  }>;
  recommendation_basis?: string[];
  automatic_decision?: {
    decision: "keep";
    selected_sha256: string;
    reason: "resolution_dominated";
    low_resolution_pixel_limit: number;
    minimum_pixel_ratio: number;
  } | null;
  decision: DuplicateDecision | null;
  selected_sha256: string | null;
  decision_updated_at: string | null;
  decision_source: "human" | "automatic" | null;
  automatic_reason: string | null;
  stale_decision: boolean;
}
