import { chromium } from "playwright";


const baseUrl = process.env.VIEWER_BASE_URL;
if (!baseUrl) {
  throw new Error("VIEWER_BASE_URL is required.");
}
const normalizedBaseUrl = baseUrl.replace(/\/+$/, "");

const browser = await chromium.launch({ channel: "msedge", headless: true });
const page = await browser.newPage({ viewport: { width: 1600, height: 1000 } });
const failures = [];
const dataDecisions = [];
const expectedUnsatisfiableRanges = new Set();
let optionalMetadataImageFailures = 0;

function assert(condition, message) {
  if (!condition) {
    throw new Error(message);
  }
}

async function apiJson(path) {
  const response = await page.request.get(`${normalizedBaseUrl}${path}`);
  assert(
    response.ok(),
    `${path} returned ${response.status()} ${response.statusText()}`,
  );
  return response.json();
}

async function allCurrentSets() {
  const limit = 250;
  const first = await apiJson(`/api/sets?limit=${limit}&offset=0`);
  const items = [...first.items];
  for (let offset = limit; offset < first.total; offset += limit) {
    const next = await apiJson(`/api/sets?limit=${limit}&offset=${offset}`);
    items.push(...next.items);
  }
  return items;
}

async function selectBrowserItem(name) {
  const button = page
    .locator(".browser-panel button")
    .filter({ hasText: name })
    .first();
  await button.click();
  assert(
    (await button.getAttribute("aria-current")) === "true",
    `${name} is not exposed as the selected browser item.`,
  );
}

async function searchForSet(setNumber) {
  await page
    .getByLabel("Search number, name, theme, or subtheme")
    .fill(setNumber);
  const card = page
    .locator(".set-card")
    .filter({ hasText: setNumber })
    .first();
  await card.waitFor();
  return card;
}

async function waitForImage(image, description) {
  await image.waitFor();
  await image.scrollIntoViewIfNeeded();
  await image.evaluate(
    (element) => {
      if (element.complete) {
        if (element.naturalWidth > 0) return undefined;
        throw new Error(`Image failed: ${element.currentSrc}`);
      }
      return new Promise((resolve, reject) => {
        element.addEventListener("load", () => resolve(undefined), {
          once: true,
        });
        element.addEventListener(
          "error",
          () => reject(new Error(`Image failed: ${element.currentSrc}`)),
          { once: true },
        );
      });
    },
  );
  assert(
    (await image.evaluate((element) => element.naturalWidth)) > 0,
    `${description} did not render.`,
  );
}

async function assertNoHorizontalOverflow(label) {
  const overflow = await page.evaluate(
    () => document.documentElement.scrollWidth > window.innerWidth,
  );
  assert(!overflow, `${label} layout has horizontal page overflow.`);
  return overflow;
}

async function assertStickySearchOccludesCategories() {
  const browserPanel = page.locator(".browser-panel");
  const searchBox = page.locator(".search-box");
  await browserPanel.evaluate((element) => {
    element.scrollTop = Math.min(500, element.scrollHeight);
  });
  const result = await searchBox.evaluate((element) => {
    const style = window.getComputedStyle(element);
    const bounds = element.getBoundingClientRect();
    const hit = document.elementFromPoint(
      bounds.left + bounds.width / 2,
      bounds.top + bounds.height / 2,
    );
    return {
      background: style.backgroundColor,
      hitInsideSearch: hit === element || element.contains(hit),
    };
  });
  assert(
    result.background !== "rgba(0, 0, 0, 0)"
      && result.background !== "transparent",
    "The sticky search row does not have an opaque background.",
  );
  assert(
    result.hitInsideSearch,
    "A scrolling category control appeared above the sticky search row.",
  );
  await browserPanel.evaluate((element) => {
    element.scrollTop = 0;
  });
}

async function exerciseRanking(name, endpoint) {
  const button = page.getByRole("button", { name, exact: true });
  if ((await button.getAttribute("class"))?.includes("selected")) {
    await page.locator(".ranking-list li").first().waitFor();
  } else {
    const response = page.waitForResponse(
      (candidate) =>
        candidate.url().includes(`/api/metadata/rankings/${endpoint}?`) &&
        candidate.status() === 200,
    );
    await button.click();
    await response;
    await page.locator(".ranking-list li").first().waitFor();
  }
  assert(
    (await button.getAttribute("class"))?.includes("selected"),
    `${name} ranking is not exposed as selected.`,
  );
}

page.on("console", (message) => {
  if (message.type() === "error") {
    if (
      message.text().includes("Failed to load resource") &&
      (
        message.location().url.includes("/api/metadata/images/")
        || message.location().url.includes(
          "/api/themes?query=stale-theme-request",
        )
        || message.location().url.includes(
          "/api/sets?limit=250&query=stale-set-request",
        )
      )
    ) {
      return;
    }
    failures.push(`console: ${message.text()}`);
  }
});
page.on("pageerror", (error) => failures.push(`pageerror: ${error.message}`));
page.on("requestfailed", (request) => {
  if (
    request.failure()?.errorText === "net::ERR_ABORTED" &&
    (
      (request.method() === "PUT" &&
        (
          request.url().includes("/reading-state")
          || request.url().includes("/api/ui/last-viewed-set")
        )) ||
      (request.method() === "DELETE" &&
        request.url().includes("/api/duplicates/groups/") &&
        request.url().endsWith("/decision"))
    )
  ) {
    return;
  }
  failures.push(
    `requestfailed: ${request.method()} ${request.url()} ${request.failure()?.errorText}`,
  );
});
page.on("response", (response) => {
  if (response.url().includes("/api/")) {
    console.log(
      `api: ${response.request().method()} ${response.status()} ${response.url()}`,
    );
  }
  const range = response.request().headers().range;
  if (
    response.status() === 416 &&
    range &&
    expectedUnsatisfiableRanges.delete(range)
  ) {
    return;
  }
  if (response.status() >= 400) {
    if (
      response.status() === 503 &&
      (
        response.url().includes("/api/themes?query=stale-theme-request")
        || response.url().includes(
          "/api/sets?limit=250&query=stale-set-request",
        )
      )
    ) {
      return;
    }
    if (
      response.status() === 502 &&
      response.url().includes("/api/metadata/images/")
    ) {
      optionalMetadataImageFailures += 1;
      return;
    }
    failures.push(`response: ${response.status()} ${response.url()}`);
  }
});

try {
  await page.goto(normalizedBaseUrl, { waitUntil: "networkidle" });
  await page.getByRole("heading", { name: "LEGO Instruction Viewer" }).waitFor();
  await assertStickySearchOccludesCategories();
  const search = page.getByLabel(
    "Search number, name, theme, or subtheme",
  );
  let releaseStaleTheme;
  let markStaleThemeStarted;
  const staleThemeGate = new Promise((resolve) => {
    releaseStaleTheme = resolve;
  });
  const staleThemeStarted = new Promise((resolve) => {
    markStaleThemeStarted = resolve;
  });
  await page.route("**/api/themes?query=stale-theme-request", async (route) => {
    markStaleThemeStarted();
    await staleThemeGate;
    await route.fulfill({
      status: 503,
      contentType: "application/json",
      body: JSON.stringify({ detail: "Expected stale request failure" }),
    });
  });
  await search.fill("stale-theme-request");
  await staleThemeStarted;
  const currentThemeResponse = page.waitForResponse(
    (response) =>
      response.url().includes("/api/themes?query=aquanauts")
      && response.status() === 200,
  );
  await search.fill("aquanauts");
  releaseStaleTheme();
  await currentThemeResponse;
  await page.waitForTimeout(100);
  assert(
    (await page.locator(".error-panel").count()) === 0,
    "A stale theme request failure overwrote the current search state.",
  );
  await page.unroute("**/api/themes?query=stale-theme-request");
  let releaseStaleSets;
  let markStaleSetsStarted;
  const staleSetsGate = new Promise((resolve) => {
    releaseStaleSets = resolve;
  });
  const staleSetsStarted = new Promise((resolve) => {
    markStaleSetsStarted = resolve;
  });
  const staleSetsPattern =
    "**/api/sets?limit=250&query=stale-set-request";
  await page.route(staleSetsPattern, async (route) => {
    markStaleSetsStarted();
    await staleSetsGate;
    await route.fulfill({
      status: 503,
      contentType: "application/json",
      body: JSON.stringify({ detail: "Expected stale set request failure" }),
    });
  });
  await search.fill("stale-set-request");
  await staleSetsStarted;
  const currentSetsResponse = page.waitForResponse(
    (response) =>
      response.url().includes("/api/sets?limit=250&query=21000")
      && response.status() === 200,
  );
  await search.fill("21000");
  await currentSetsResponse;
  releaseStaleSets();
  await page.waitForTimeout(100);
  assert(
    (await page.locator(".error-panel").count()) === 0,
    "A stale set-list request failure overwrote the current search state.",
  );
  await page.unroute(staleSetsPattern);
  await search.fill("aquanauts");
  await page.getByRole("button", { name: /Aquazone/ }).click();
  assert(
    (await search.inputValue()) === "aquanauts",
    "Selecting a theme did not refine the active search.",
  );
  await search.fill("classic space");
  assert(
    (await page.locator('h2:has-text("Themes") + .list button.selected').count())
      === 0,
    "Editing a query did not clear the previous theme refinement.",
  );
  await page.keyboard.press("Control+f");
  assert(
    await search.evaluate((element) => document.activeElement === element),
    "Ctrl+F did not focus app search.",
  );
  await search.press("Escape");
  assert((await search.inputValue()) === "", "Escape did not clear search.");
  const detailRaceResult = await apiJson("/api/sets?query=21000&limit=1");
  const detailRaceSet = detailRaceResult.items[0];
  assert(detailRaceSet, "A local set is required for the detail race test.");
  let releaseDetail;
  let markDetailStarted;
  const detailGate = new Promise((resolve) => {
    releaseDetail = resolve;
  });
  const detailStarted = new Promise((resolve) => {
    markDetailStarted = resolve;
  });
  const detailPattern = `**/api/sets/${detailRaceSet.id}`;
  await page.route(detailPattern, async (route) => {
    markDetailStarted();
    const response = await route.fetch();
    await detailGate;
    await route.fulfill({ response });
  });
  const detailRaceCard = await searchForSet(detailRaceSet.set_number);
  await detailRaceCard.click();
  await detailStarted;
  await page.getByRole("button", { name: "Missing", exact: true }).click();
  releaseDetail();
  await page.waitForTimeout(100);
  assert(
    (await page.getByRole("heading", {
      name: new RegExp(`^${detailRaceSet.set_number}:`),
    }).count()) === 0,
    "A stale set-detail response reopened after changing modes.",
  );
  assert(
    (await page.getByText("Loading set details...").count()) === 0,
    "A mode change left stale detail loading state active.",
  );
  await page.unroute(detailPattern);
  await page.getByLabel("Clear filters").click();
  await page.getByRole("button", { name: "All", exact: true }).click();
  const allModeStub = await searchForSet("6195");
  const exactAllModeStub = page.locator(".set-card").filter({
    has: page.locator("strong").filter({ hasText: /^6195$/ }),
  });
  assert(
    (await exactAllModeStub.count()) === 1,
    "All mode did not deduplicate the canonical 6195 catalog identity.",
  );
  assert(
    (await allModeStub.getAttribute("class"))?.includes("missing"),
    "All mode did not include the canonical missing-set stub.",
  );
  await allModeStub.click();
  await page
    .getByRole("heading", { name: /6195: Neptune Discovery Lab/ })
    .waitFor();
  await page.getByText("metadata-only catalog entry").waitFor();
  await page.route(
    "**/api/completeness/sets/*/discover-instructions",
    async (route) => {
      await route.fulfill({
        contentType: "application/json",
        body: JSON.stringify({
          set_number: "6195",
          status: "found",
          sources: [
            {
              candidate_id: "fixture-6195",
              source: "lego_public_cdn",
              provider_id: "lego_historic",
              provider_name: "LEGO public historic catalog",
              source_kind: "official",
              automation: "confirmation_required",
              download_eligibility: "confirmable",
              matched_set_number: "6195",
              confidence_reasons: [
                "source class: official",
                "set number match: 6195",
              ],
              label: "Official LEGO instruction PDF",
              file_name: "6195.pdf",
              url: "https://www.lego.com/cdn/6195.pdf",
              declared_size: 1234,
              discovery_source: "acceptance_fixture",
            },
          ],
          manual_actions: [
            {
              provider_id: "peeron",
              provider_name: "Open Peeron scan library",
              source_kind: "fan_scan",
              automation: "manual_only",
              label: "Open Peeron scan library",
              url: "http://www.peeron.com/scans/6195-1/",
              description: "Review the community scan manually.",
              actionable: false,
            },
          ],
          checked_sources: ["LEGO public historic catalog"],
          checked_at: new Date().toISOString(),
          issues: [],
          errors: [],
          cached: false,
        }),
      });
    },
  );
  await page.getByRole("button", { name: "Find instruction files" }).click();
  await page.getByText("Found 1 instruction file").waitFor();
  await page.getByText("6195.pdf").waitFor();
  await page.getByText("Additional sources to check manually").waitFor();
  await page.unroute(
    "**/api/completeness/sets/*/discover-instructions",
  );
  await page.getByLabel("Clear filters").click();
  const localAllCard = await searchForSet(detailRaceSet.set_number);
  assert(
    !((await localAllCard.getAttribute("class")) ?? "").includes("missing"),
    "A catalog stub overrode an available local set in All mode.",
  );
  await page.getByLabel("Clear filters").click();
  const completenessThemes = page.waitForResponse((response) =>
    response.url().includes("/api/completeness/themes"),
  );
  await page.getByRole("button", { name: "Missing", exact: true }).click();
  await completenessThemes;
  await selectBrowserItem("Aquazone");
  await selectBrowserItem("Aquanauts");
  await page.getByText("6 results").waitFor();
  const aquanautsMissing = await page.locator(".set-card").count();
  if (aquanautsMissing !== 6) {
    throw new Error(
      `Aquanauts expected 6 missing sets, found ${aquanautsMissing}`,
    );
  }
  const missingCard = page.locator(".set-card").filter({ hasText: "6195" });
  await missingCard.click();
  await page
    .getByRole("heading", { name: /6195: Neptune Discovery Lab/ })
    .waitFor();
  await page.getByText("metadata-only catalog entry").waitFor();
  await page.getByText("Rebrickable catalog metadata").waitFor();
  await page.getByRole("heading", { name: "Color palette" }).waitFor();
  await page.getByText("Complete parts inventory").click();
  await page.locator(".parts-grid article").first().waitFor();
  if (process.env.VIEWER_MISSING_SCREENSHOT) {
    await page.screenshot({
      path: process.env.VIEWER_MISSING_SCREENSHOT,
      fullPage: true,
    });
  }
  const completenessStatus = await apiJson("/api/status");
  assert(
    completenessStatus.completeness.catalog_review_sets >= 3959,
    "Known review-only catalog records are not exposed as stubs.",
  );
  const missingThemes = await apiJson("/api/completeness/themes");
  const spaceGapTheme = missingThemes.find(
    (theme) => theme.name === "Space",
  );
  assert(spaceGapTheme, "Space catalog-review stubs are unavailable.");
  const classicSpaceStub = await apiJson(
    `/api/completeness/sets?theme_id=${spaceGapTheme.id}&query=497&limit=10`,
  );
  assert(
    classicSpaceStub.items.some(
      (item) =>
        item.set_number === "497" &&
        item.availability === "catalog_review",
    ),
    "Classic Space set 497 is not exposed as a catalog-review stub.",
  );
  // Newer completeness reports name this group "Official-only review".
  const officialGapTheme = missingThemes.find((theme) =>
    ["Official-only review", "Official Catalog"].includes(theme.name),
  );
  assert(
    officialGapTheme,
    "Official Catalog placeholders are unavailable in Missing mode.",
  );
  const officialReview = await apiJson(
    `/api/completeness/sets?theme_id=${officialGapTheme.id}&query=1299&limit=10`,
  );
  assert(
    officialReview.items.some(
      (item) =>
        item.set_number === "1299" &&
        item.availability === "catalog_review" &&
        item.official_classification === "needs_review",
    ),
    "Official product 1299 is not exposed as a classification-needed entry.",
  );
  await page.getByRole("button", { name: "All", exact: true }).click();
  await page.getByRole("button", { name: "All", exact: true }).click();
  const themes = await apiJson("/api/themes");
  const officialTheme = themes.find(
    (theme) => theme.name === "Official Catalog",
  );
  assert(officialTheme, "Official Catalog is missing from the local catalog.");
  const officialSubthemes = await apiJson(
    `/api/themes/${officialTheme.id}/subthemes`,
  );
  const officialUnmapped = officialSubthemes.find(
    (theme) => theme.name === "_Unmapped",
  );
  assert(
    officialUnmapped,
    "Official Catalog _Unmapped subtheme is missing.",
  );
  const officialSets = await apiJson(
    `/api/sets?root_theme_id=${officialTheme.id}&theme_id=${officialUnmapped.id}&query=45835&limit=10`,
  );
  const officialSet = officialSets.items.find(
    (item) => item.set_number === "45835",
  );
  assert(officialSet, "Official-only set 45835 is missing after reindex.");
  const officialDetail = await apiJson(`/api/sets/${officialSet.id}`);
  const officialBooklets = officialDetail.files.filter(
    (file) => file.kind === "booklet",
  );
  assert(
    officialBooklets.length === 8,
    `Official-only set 45835 expected 8 booklets, found ${officialBooklets.length}.`,
  );
  assert(
    !officialDetail.title.includes("\uFFFD"),
    "Official-only set 45835 title contains a replacement glyph.",
  );
  await selectBrowserItem("Official Catalog");
  await selectBrowserItem("Unmapped");
  const officialCard = await searchForSet("45835");
  await officialCard.click();
  const officialHeading = await page
    .getByRole("heading", { name: /^45835:/ })
    .innerText();
  assert(
    !officialHeading.includes("\uFFFD"),
    "Official-only set heading contains a replacement glyph.",
  );
  await page.locator(".booklet-picker select").waitFor();
  await page.locator(".pdfViewer .page").first().waitFor({ timeout: 30000 });
  await page.locator(".pdfViewer canvas").first().waitFor({ timeout: 30000 });
  const officialRange = await page.request.get(
    `${normalizedBaseUrl}/api/booklets/${officialBooklets[0].id}/content`,
    { headers: { Range: "bytes=0-127" } },
  );
  assert(
    officialRange.status() === 206 &&
      (await officialRange.body()).length === 128,
    "Official-only booklet range delivery failed.",
  );

  await page.getByRole("button", { name: "All", exact: true }).click();
  await page.getByLabel("Clear filters").click();
  const restoredTheme = themes.find((theme) => theme.name === "Bionicle");
  if (!restoredTheme) {
    throw new Error("Restored Bionicle theme is missing from the local catalog.");
  }
  const restoredThemeSets = await apiJson(
    `/api/sets?root_theme_id=${restoredTheme.id}&limit=1`,
  );
  const restoredSets = await apiJson(
    `/api/sets?root_theme_id=${restoredTheme.id}&query=10023&limit=250`,
  );
  if (restoredSets.total < 1) {
    throw new Error("Restored Bionicle set 10023 is missing from the local catalog.");
  }
  const restoredSet = restoredSets.items.find(
    (item) =>
      item.set_number === "10023" && item.title === "Master Builder Set",
  );
  if (!restoredSet) {
    throw new Error(
      "Restored Bionicle identity 10023: Master Builder Set is unavailable.",
    );
  }
  const restoredDetail = await apiJson(`/api/sets/${restoredSet.id}`);
  assert(
    restoredDetail.theme === "Bionicle" &&
      restoredDetail.subtheme === "_General",
    `Restored set 10023 has unexpected identity ${restoredDetail.theme} / ${restoredDetail.subtheme}.`,
  );
  const restoredBooklet = restoredDetail.files.find(
    (file) =>
      file.kind === "booklet" && file.display_name === "4183378.pdf",
  );
  if (!restoredBooklet) {
    throw new Error(
      "Restored Bionicle set 10023 is missing booklet 4183378.pdf.",
    );
  }
  await selectBrowserItem("Bionicle");
  await selectBrowserItem("General");
  const restoredCard = await searchForSet("10023");
  const managedRepresentative = restoredCard.locator("img").first();
  assert(
    (await managedRepresentative.getAttribute("src")) ===
      "/api/media/sets/10023/representative",
    "Restored set 10023 is not using its managed representative.",
  );
  await waitForImage(managedRepresentative, "Managed representative");
  const managedRepresentativeResponse = await page.request.get(
    `${normalizedBaseUrl}/api/media/sets/10023/representative`,
  );
  assert(
    managedRepresentativeResponse.status() === 200 &&
      managedRepresentativeResponse.headers()["content-type"]?.startsWith(
        "image/webp",
      ),
    "Managed representative did not return a WebP image.",
  );
  await restoredCard.click();
  await page
    .getByRole("heading", { name: "10023: Master Builder Set" })
    .waitFor();
  await page
    .locator(".booklet-picker select")
    .selectOption({ label: "4183378.pdf" });
  await page.getByRole("heading", { name: "Set images" }).waitFor();
  const managedGalleryImages = page.locator(
    ".managed-media-strip img[src^='/api/media/assets/']",
  );
  await managedGalleryImages.first().waitFor();
  assert(
    (await managedGalleryImages.count()) > 0,
    "Restored set 10023 has no managed gallery images.",
  );
  await waitForImage(managedGalleryImages.first(), "Managed gallery image");
  await managedGalleryImages.first().click();
  const managedLightbox = page.getByRole("dialog", { name: "Image viewer" });
  await managedLightbox.waitFor();
  await waitForImage(
    managedLightbox.locator("img"),
    "Managed full-size image",
  );
  await managedLightbox
    .getByRole("button", { name: "Close image viewer" })
    .click();
  await managedLightbox.waitFor({ state: "hidden" });

  const catalogGallerySummary = page
    .locator("summary")
    .filter({ hasText: "Additional catalog images" });
  await catalogGallerySummary.click();
  const catalogGalleryImage = page
    .locator(
      ".metadata-section[open] .catalog-gallery img[src*='/gallery/']",
    )
    .first();
  await catalogGalleryImage.waitFor();
  await waitForImage(catalogGalleryImage, "Additional catalog image");
  await catalogGalleryImage.click();
  const catalogLightbox = page.getByRole("dialog", { name: "Image viewer" });
  await catalogLightbox.waitFor();
  await waitForImage(
    catalogLightbox.locator("img"),
    "Catalog full-size image",
  );
  await page.keyboard.press("Escape");
  await catalogLightbox.waitFor({ state: "hidden" });

  const validRange = await page.request.get(
    `${normalizedBaseUrl}/api/booklets/${restoredBooklet.id}/content`,
    { headers: { Range: "bytes=0-127" } },
  );
  assert(validRange.status() === 206, "Valid booklet range did not return 206.");
  assert(
    validRange.headers()["content-range"] ===
      `bytes 0-127/${restoredBooklet.size_bytes}`,
    `Unexpected Content-Range: ${validRange.headers()["content-range"]}`,
  );
  assert(
    (await validRange.body()).length === 128,
    "Valid booklet range did not return 128 bytes.",
  );
  const invalidRangeHeader =
    `bytes=${restoredBooklet.size_bytes}-${restoredBooklet.size_bytes + 127}`;
  expectedUnsatisfiableRanges.add(invalidRangeHeader);
  const invalidRange = await page.request.get(
    `${normalizedBaseUrl}/api/booklets/${restoredBooklet.id}/content`,
    {
      headers: {
        Range: invalidRangeHeader,
      },
    },
  );
  expectedUnsatisfiableRanges.delete(invalidRangeHeader);
  assert(
    invalidRange.status() === 416,
    "Unsatisfiable booklet range did not return 416.",
  );
  assert(
    invalidRange.headers()["content-range"] ===
      `bytes */${restoredBooklet.size_bytes}`,
    `Unexpected unsatisfiable Content-Range: ${invalidRange.headers()["content-range"]}`,
  );
  assert(
    expectedUnsatisfiableRanges.size === 0,
    "Expected unsatisfiable range response was not observed.",
  );

  const clearedSearchResponse = page.waitForResponse(
    (response) =>
      response.url().includes("/api/sets?") &&
      !response.url().includes("query="),
  );
  await page
    .getByLabel("Search number, name, theme, or subtheme")
    .fill("");
  await clearedSearchResponse;
  const architectureTheme = themes.find(
    (theme) => theme.name === "Architecture",
  );
  assert(architectureTheme, "Architecture theme is missing from the catalog.");
  const rootThemeResponse = page.waitForResponse(
    (response) =>
      response.url().includes("/api/sets?") &&
      response.url().includes(`root_theme_id=${architectureTheme.id}`) &&
      !response.url().includes("query="),
  );
  await selectBrowserItem("Architecture");
  const rootThemeResult = await (await rootThemeResponse).json();
  if (rootThemeResult.total !== architectureTheme.set_count) {
    throw new Error(
      `Architecture theme count ${architectureTheme.set_count} disagrees with ${rootThemeResult.total} returned sets.`,
    );
  }
  const subthemeResponse = page.waitForResponse(
    (response) =>
      response.url().includes("/api/sets?") &&
      response.url().includes("theme_id="),
  );
  await selectBrowserItem("General");
  await subthemeResponse;
  const setCard = await searchForSet("21000");
  await setCard.click();
  if ((await setCard.getAttribute("aria-current")) !== "true") {
    throw new Error("Selected set is not exposed.");
  }
  await page.getByRole("heading", { name: /21000:/ }).waitFor();
  await page.getByText("Rebrickable catalog metadata").waitFor();
  const setProfileImage = page.locator(".metadata-title > img");
  await waitForImage(setProfileImage, "Set profile image");
  const setProfileImageBox = await setProfileImage.boundingBox();
  assert(
    setProfileImageBox &&
      setProfileImageBox.width >= 240 &&
      setProfileImageBox.height >= 180,
    "Set profile image is not displayed at the enlarged profile size.",
  );
  await page.getByText("Instruction pages").waitFor();
  await page.locator(".booklet-picker select").waitFor();
  await page.locator(".pdfViewer .page").first().waitFor({ timeout: 30000 });
  await page.locator(".pdfViewer canvas").first().waitFor({ timeout: 30000 });
  await page.getByRole("button", { name: "Zoom in" }).waitFor();
  await page.getByRole("button", { name: "Fit page" }).waitFor();
  const setHeading = await page
    .getByRole("heading", { name: /21000:/ })
    .innerText();
  const renderedPages = await page.locator(".pdfViewer .page").count();
  await page.reload({ waitUntil: "networkidle" });
  await page.getByRole("heading", { name: /21000:/ }).waitFor();
  assert(
    (await page
      .getByLabel("Search number, name, theme, or subtheme")
      .inputValue()) === "",
    "Search filters were unexpectedly restored after reload.",
  );
  await page
    .getByLabel("Search number, name, theme, or subtheme")
    .fill("no-such-lego-set-zzzz");
  await page.getByText("No sets match the current filters.").waitFor();
  await searchForSet("21000");

  await page.getByRole("button", { name: "All", exact: true }).click();
  const currentSets = await allCurrentSets();
  const imageNeededSet = currentSets.find(
    (item) =>
      !item.managed_image_available &&
      !item.representative_image_id &&
      !item.metadata_image_available,
  );
  if (imageNeededSet) {
    const imageNeededCard = await searchForSet(imageNeededSet.set_number);
    await imageNeededCard.getByText("Image needed", { exact: true }).waitFor();
    dataDecisions.push(
      `image-needed:${imageNeededSet.set_number} current unresolved set`,
    );
  } else {
    assert(
      currentSets.length > 0 &&
        currentSets.every(
          (item) =>
            item.managed_image_available ||
            item.representative_image_id ||
            item.metadata_image_available,
        ),
      "Current-set image health could not be established through /api/sets.",
    );
    dataDecisions.push("image-needed:none, API reports zero unresolved current sets");
  }

  const rebrickableFallbackCandidates = currentSets.filter(
    (item) =>
      !item.managed_image_available &&
      !item.representative_image_id &&
      item.metadata_image_available,
  );
  let rebrickableFallbackSet;
  for (const candidate of rebrickableFallbackCandidates) {
    const response = await page.request.get(
      `${normalizedBaseUrl}/api/metadata/images/set/${encodeURIComponent(
        candidate.set_number,
      )}`,
    );
    if (response.ok()) {
      rebrickableFallbackSet = candidate;
      break;
    }
  }
  if (rebrickableFallbackSet) {
    const fallbackCard = await searchForSet(rebrickableFallbackSet.set_number);
    const fallbackImage = fallbackCard.locator("img").first();
    const fallbackSource = await fallbackImage.getAttribute("src");
    assert(
      fallbackSource ===
        `/api/metadata/images/set/${encodeURIComponent(
          rebrickableFallbackSet.set_number,
        )}` ||
        fallbackSource ===
          `/api/media/sets/${encodeURIComponent(
            rebrickableFallbackSet.set_number,
          )}/representative`,
      `${rebrickableFallbackSet.set_number} is not using the fetched fallback image.`,
    );
    await waitForImage(fallbackImage, "Rebrickable fallback image");
    dataDecisions.push(
      `rebrickable-fallback:${rebrickableFallbackSet.set_number}`,
    );
  } else {
    dataDecisions.push(
      `rebrickable-fallback:skipped, ${rebrickableFallbackCandidates.length} eligible images unavailable`,
    );
  }

  await page.getByText("Tools").click();
  await page.getByRole("button", { name: "Browse rankings" }).click();
  await page.getByRole("heading", { name: "LEGO set rankings" }).waitFor();
  await exerciseRanking("Most parts", "largest");
  await exerciseRanking("Oldest", "oldest");
  await exerciseRanking("Newest", "newest");
  await exerciseRanking("Most instruction pages", "pages");
  await page.getByRole("button", { name: "Close rankings" }).click();

  const duplicateStatus = await apiJson("/api/duplicates/status");
  assert(
    duplicateStatus.available && duplicateStatus.total > 0,
    `Expected an available duplicate queue, found ${duplicateStatus.total}.`,
  );
  dataDecisions.push(`duplicate-groups:${duplicateStatus.total}`);
  const duplicateReviewButton = page.getByRole("button", {
    name: "Review duplicate images",
  });
  if (!(await duplicateReviewButton.isVisible())) {
    await page.getByText("Tools").click();
  }
  await duplicateReviewButton.click();
  await page
    .getByRole("heading", { name: "Near-duplicate images" })
    .waitFor();
  await page.goBack();
  await page
    .getByRole("heading", { name: "Near-duplicate images" })
    .waitFor({ state: "hidden" });
  await page.locator(".sets-panel").waitFor();
  await page.goForward();
  await page
    .getByRole("heading", { name: "Near-duplicate images" })
    .waitFor();
  await page.getByRole("heading", { name: "Choose the image to keep" }).waitFor();
  const duplicateMembers = page.locator(".duplicate-member");
  assert(
    (await duplicateMembers.count()) >= 2,
    "Duplicate review did not show images side by side.",
  );
  await waitForImage(
    duplicateMembers.first().locator("img"),
    "Duplicate comparison image",
  );
  await duplicateMembers.first().getByText(/\d+ x \d+/).waitFor();
  await duplicateMembers.first().getByText(/KB|MB| B/).waitFor();
  const initialDuplicateGroup = await page
    .locator(".duplicate-comparison .eyebrow")
    .textContent();
  const saveDecisionResponse = page.waitForResponse(
    (response) =>
      response.request().method() === "PUT" &&
      response.url().includes("/api/duplicates/groups/") &&
      response.url().endsWith("/decision") &&
      response.status() === 200,
  );
  await duplicateMembers
    .first()
    .getByRole("button", { name: "Keep and go next" })
    .click();
  await saveDecisionResponse;
  await page.waitForFunction(
    (initialGroup) =>
      document.querySelector(".duplicate-comparison .eyebrow")?.textContent !==
      initialGroup,
    initialDuplicateGroup,
  );
  await page.getByRole("button", { name: "Previous group" }).click();
  await page.waitForFunction(
    (initialGroup) =>
      document.querySelector(".duplicate-comparison .eyebrow")?.textContent ===
      initialGroup,
    initialDuplicateGroup,
  );
  await duplicateMembers
    .first()
    .getByRole("button", { name: "Selected to keep" })
    .waitFor();
  if (process.env.VIEWER_DUPLICATE_SCREENSHOT) {
    await page.screenshot({
      path: process.env.VIEWER_DUPLICATE_SCREENSHOT,
      fullPage: true,
    });
  }
  const clearDecisionResponse = page.waitForResponse(
    (response) =>
      response.request().method() === "DELETE" &&
      response.url().includes("/api/duplicates/groups/") &&
      response.url().endsWith("/decision") &&
      response.status() === 204,
  );
  await page.getByRole("button", { name: "Clear decision" }).click();
  await clearDecisionResponse;
  await duplicateMembers
    .first()
    .getByRole("button", { name: "Keep and go next" })
    .waitFor();

  const restorePage = await browser.newPage({
    viewport: { width: 1200, height: 800 },
  });
  let releaseRestore;
  let markRestoreStarted;
  const restoreGate = new Promise((resolve) => {
    releaseRestore = resolve;
  });
  const restoreStarted = new Promise((resolve) => {
    markRestoreStarted = resolve;
  });
  await restorePage.route("**/api/ui/last-viewed-set", async (route) => {
    markRestoreStarted();
    const response = await route.fetch();
    await restoreGate;
    await route.fulfill({ response });
  });
  await restorePage.goto(normalizedBaseUrl, { waitUntil: "domcontentloaded" });
  await restorePage
    .getByRole("heading", { name: "LEGO Instruction Viewer" })
    .waitFor();
  await restoreStarted;
  const restoreSearch = restorePage.getByLabel(
    "Search number, name, theme, or subtheme",
  );
  await restoreSearch.fill("aquanauts");
  releaseRestore();
  await restorePage.waitForTimeout(500);
  assert(
    (await restoreSearch.inputValue()) === "aquanauts",
    "Startup restore overwrote a newer user search.",
  );
  await restorePage.close();

  const savedRestore = await apiJson("/api/ui/last-viewed-set");
  assert(savedRestore, "A saved set is required for restore ownership testing.");
  const savedRestoreLookup = await apiJson(
    `/api/sets?query=${encodeURIComponent(savedRestore.set_number)}&limit=20`,
  );
  const savedRestoreSet = savedRestoreLookup.items.find(
    (item) => item.set_number === savedRestore.set_number,
  );
  assert(
    savedRestoreSet,
    "A local saved set is required for restore ownership testing.",
  );
  const restoreDetailPage = await browser.newPage({
    viewport: { width: 1200, height: 800 },
  });
  let releaseRestoreDetail;
  let markRestoreDetailStarted;
  const restoreDetailGate = new Promise((resolve) => {
    releaseRestoreDetail = resolve;
  });
  const restoreDetailStarted = new Promise((resolve) => {
    markRestoreDetailStarted = resolve;
  });
  const restoreDetailPattern = `**/api/sets/${savedRestoreSet.id}`;
  await restoreDetailPage.route(restoreDetailPattern, async (route) => {
    markRestoreDetailStarted();
    const response = await route.fetch();
    await restoreDetailGate;
    await route.fulfill({ response });
  });
  await restoreDetailPage.goto(normalizedBaseUrl, {
    waitUntil: "domcontentloaded",
  });
  await restoreDetailPage
    .getByRole("heading", { name: "LEGO Instruction Viewer" })
    .waitFor();
  await restoreDetailStarted;
  await restoreDetailPage
    .getByLabel("Search number, name, theme, or subtheme")
    .fill("aquanauts");
  releaseRestoreDetail();
  await restoreDetailPage.waitForTimeout(500);
  assert(
    (await restoreDetailPage.getByRole("heading", {
      name: new RegExp(`^${savedRestore.set_number}:`),
    }).count()) === 0,
    "Startup restore detail reopened after newer user navigation.",
  );
  await restoreDetailPage.close();

  const subthemeRacePage = await browser.newPage({
    viewport: { width: 1200, height: 800 },
  });
  await subthemeRacePage.goto(normalizedBaseUrl, { waitUntil: "networkidle" });
  const aquazoneTheme = themes.find((theme) => theme.name === "Aquazone");
  assert(aquazoneTheme, "Aquazone is required for the subtheme race test.");
  let releaseSubthemes;
  let markSubthemesStarted;
  const subthemesGate = new Promise((resolve) => {
    releaseSubthemes = resolve;
  });
  const subthemesStarted = new Promise((resolve) => {
    markSubthemesStarted = resolve;
  });
  const subthemesPattern =
    `**/api/themes/${aquazoneTheme.id}/subthemes`;
  await subthemeRacePage.route(subthemesPattern, async (route) => {
    markSubthemesStarted();
    const response = await route.fetch();
    await subthemesGate;
    await route.fulfill({ response });
  });
  await subthemeRacePage
    .locator(".browser-panel button")
    .filter({ hasText: "Aquazone" })
    .first()
    .click();
  await subthemesStarted;
  await subthemeRacePage
    .getByLabel("Search number, name, theme, or subtheme")
    .fill("21000");
  releaseSubthemes();
  await subthemeRacePage.waitForTimeout(500);
  assert(
    (await subthemeRacePage
      .locator(".browser-panel button")
      .filter({ hasText: "Aquanauts" })
      .count()) === 0,
    "A stale subtheme response repopulated after a query change.",
  );
  assert(
    (await subthemeRacePage.locator(".error-panel").count()) === 0,
    "A stale subtheme request published an obsolete error.",
  );
  await subthemeRacePage.close();

  await page.goto(normalizedBaseUrl, { waitUntil: "networkidle" });
  await page.getByRole("heading", { name: "LEGO Instruction Viewer" }).waitFor();

  const desktopOverflow = await assertNoHorizontalOverflow("Desktop");
  await page.setViewportSize({ width: 1024, height: 768 });
  await page.waitForTimeout(300);
  const compactOverflow = await assertNoHorizontalOverflow("Compact");
  await page.setViewportSize({ width: 375, height: 812 });
  await page.waitForTimeout(300);
  const mobileOverflow = await assertNoHorizontalOverflow("375px mobile");
  await page.getByRole("heading", { name: "LEGO Instruction Viewer" }).waitFor();
  await page
    .getByLabel("Search number, name, theme, or subtheme")
    .waitFor();
  await page.getByRole("button", { name: "All", exact: true }).waitFor();
  await page.getByText("Tools").waitFor();
  const mobileLayout = await page.evaluate(() => {
    const main = document.querySelector("main");
    const panels = [...document.querySelectorAll("main > section, main > aside")];
    const controls = [
      ...document.querySelectorAll(".set-view-heading button"),
    ];
    return {
      mainDirection: main ? getComputedStyle(main).flexDirection : "",
      widestPanel: Math.max(
        0,
        ...panels.map((panel) => panel.getBoundingClientRect().width),
      ),
      narrowControls: controls.filter(
        (control) =>
          control.getBoundingClientRect().height < 40 ||
          control.getBoundingClientRect().width < 40,
      ).length,
    };
  });
  assert(
    mobileLayout.mainDirection === "column",
    "Mobile main content is not stacked in one column.",
  );
  assert(
    mobileLayout.widestPanel <= 375,
    `Mobile panel exceeds the viewport at ${mobileLayout.widestPanel}px.`,
  );
  assert(
    mobileLayout.narrowControls === 0,
    "Mobile set controls are smaller than the useful 40px minimum.",
  );
  await page.screenshot({
    path: process.env.VIEWER_SCREENSHOT || "viewer-e2e.png",
    fullPage: true,
  });
  if (failures.length > 0) {
    throw new Error(failures.join("\n"));
  }
  console.log(
    JSON.stringify({
      title: await page.title(),
      architectureSets: rootThemeResult.total,
      aquanautsMissing,
      restoredThemeSets: restoredThemeSets.total,
      setHeading,
      renderedPages,
      desktopOverflow,
      compactOverflow,
      mobileOverflow,
      duplicateGroups: duplicateStatus.total,
      optionalMetadataImageFailures,
      dataDecisions,
    }),
  );
} catch (error) {
  await page.screenshot({
    path: process.env.VIEWER_SCREENSHOT || "viewer-e2e-failure.png",
    fullPage: true,
  });
  console.error(
    JSON.stringify({
      error: error instanceof Error ? error.message : String(error),
      failures,
      body: (await page.locator("body").innerText()).slice(0, 8000),
    }),
  );
  throw error;
} finally {
  await browser.close();
}
