import { chromium } from "playwright";


const baseUrl = process.env.VIEWER_BASE_URL?.replace(/\/+$/, "");
if (!baseUrl) {
  throw new Error("VIEWER_BASE_URL is required.");
}

const browser = await chromium.launch({
  channel: "msedge",
  headless: true,
});
const page = await browser.newPage({
  viewport: { width: 1600, height: 1000 },
});

try {
  await page.goto(baseUrl, { waitUntil: "networkidle" });
  await page
    .getByRole("heading", { name: "LEGO Instruction Viewer" })
    .waitFor();

  const browserPanel = page.locator(".browser-panel");
  const searchBox = page.locator(".search-box");
  await browserPanel.evaluate((element) => {
    element.scrollTop = Math.min(500, element.scrollHeight);
  });
  const sticky = await searchBox.evaluate((element) => {
    const style = window.getComputedStyle(element);
    const bounds = element.getBoundingClientRect();
    const hit = document.elementFromPoint(
      bounds.left + bounds.width / 2,
      bounds.top + bounds.height / 2,
    );
    return {
      opaque: style.backgroundColor !== "rgba(0, 0, 0, 0)",
      onTop: hit === element || element.contains(hit),
    };
  });
  if (!sticky.opaque || !sticky.onTop) {
    throw new Error("Sticky search controls do not occlude categories.");
  }

  await page.route(
    "**/api/completeness/sets/*/discover-instructions",
    async (route) => {
      await route.fulfill({
        contentType: "application/json",
        body: JSON.stringify({
          set_number: "6195",
          status: "partial",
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
              discovery_source: "smoke_fixture",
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
          issues: [
            {
              provider_id: "internet_archive",
              provider_name: "Internet Archive",
              matched_set_number: "6195",
              code: "timeout",
              message: "Timed out",
              retryable: true,
            },
          ],
          errors: [],
          cached: false,
        }),
      });
    },
  );

  const search = page.getByLabel(
    "Search number, name, theme, or subtheme",
  );
  await search.fill("6195");
  const card = page
    .locator(".set-card")
    .filter({
      has: page.locator("strong").filter({ hasText: /^6195$/ }),
    })
    .first();
  await card.waitFor();
  await card.click();
  await page
    .getByRole("heading", { name: /6195: Neptune Discovery Lab/ })
    .waitFor();
  await page
    .getByRole("button", { name: "Find instruction files" })
    .click();
  await page.getByText("Found 1 instruction file").waitFor();
  await page.getByText("6195.pdf").waitFor();
  await page.getByText(/Search incomplete/).waitFor();
  const manualSources = page.locator(".instruction-manual-sources");
  await manualSources
    .getByText("Additional sources to check manually")
    .waitFor();
  if ((await manualSources.locator("a").count()) !== 0) {
    throw new Error("HTTP-only manual source was rendered as a link.");
  }

  const missing = await page.request.get(
    `${baseUrl}/api/completeness/sets?limit=20`,
  );
  const missingPayload = await missing.json();
  const otherSet = missingPayload.items.find(
    (item) =>
      item.set_number !== "6195"
      && item.availability !== "catalog_review",
  );
  if (!otherSet) {
    throw new Error("No second missing set was available for the race test.");
  }

  await page.unroute(
    "**/api/completeness/sets/*/discover-instructions",
  );
  let releaseDiscovery;
  let markDiscoveryStarted;
  const discoveryGate = new Promise((resolve) => {
    releaseDiscovery = resolve;
  });
  const discoveryStarted = new Promise((resolve) => {
    markDiscoveryStarted = resolve;
  });
  await page.route(
    "**/api/completeness/sets/*/discover-instructions",
    async (route) => {
      markDiscoveryStarted();
      await discoveryGate;
      await route.fulfill({
        contentType: "application/json",
        body: JSON.stringify({
          set_number: "6195",
          status: "found",
          sources: [],
          manual_actions: [],
          checked_sources: [],
          checked_at: new Date().toISOString(),
          issues: [],
          errors: [],
          cached: false,
        }),
      });
    },
  );
  await page.getByRole("button", { name: "Search again" }).click();
  await discoveryStarted;
  await search.fill(otherSet.set_number);
  const otherCard = page
    .locator(".set-card")
    .filter({
      has: page
        .locator("strong")
        .filter({ hasText: new RegExp(`^${otherSet.set_number}$`) }),
    })
    .first();
  await otherCard.waitFor();
  await otherCard.click();
  await page
    .getByRole("heading", {
      name: new RegExp(`^${otherSet.set_number}:`),
    })
    .waitFor();
  releaseDiscovery();
  await page.waitForTimeout(100);
  if ((await page.getByText("Found 1 instruction file").count()) !== 0) {
    throw new Error("A stale discovery result appeared under another set.");
  }

  console.log(
    "Discovery smoke passed: sticky controls and multi-source results.",
  );
} finally {
  await browser.close();
}
