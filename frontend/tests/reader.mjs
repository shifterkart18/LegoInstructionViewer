// Focused checks for the instruction reader: page navigation, keyboard
// controls, focus mode, booklet switching, position saving and bookmarks.
// Run against a viewer whose data you don't mind touching:
//   $env:VIEWER_BASE_URL = "http://127.0.0.1:<port>"; npm run test:reader
// It restores the reading positions it changes and deletes its bookmark.
import { chromium } from "playwright";

const baseUrl = process.env.VIEWER_BASE_URL?.replace(/\/+$/, "");
if (!baseUrl) throw new Error("VIEWER_BASE_URL is required.");

const browser = await chromium.launch({ channel: "msedge", headless: true });
const page = await browser.newPage({ viewport: { width: 1600, height: 1000 } });
const failures = [];
page.on("console", (message) => {
  if (message.type() === "error") failures.push(`console: ${message.text()}`);
});
page.on("pageerror", (error) => failures.push(`pageerror: ${error.message}`));

function assert(condition, message) {
  if (!condition) throw new Error(message);
}

async function apiJson(path, init) {
  const response = await page.request.fetch(`${baseUrl}${path}`, init);
  assert(response.ok(), `${path} returned ${response.status()}`);
  return response.status() === 204 ? null : response.json();
}

async function findMultiBookletSet() {
  const limit = 250;
  for (let offset = 0; ; offset += limit) {
    const result = await apiJson(`/api/sets?limit=${limit}&offset=${offset}`);
    const match = result.items.find(
      (item) =>
        item.booklet_count >= 2 &&
        (!item.availability || item.availability === "available"),
    );
    if (match) return match;
    if (offset + limit >= result.total) return null;
  }
}

const pageInput = page.getByLabel("Current page");
const pagesArea = page.locator(".pdf-container");
const bookletLabel = page.locator(".reader-booklets span");

async function expectPage(value, message) {
  await page.waitForFunction(
    (expected) =>
      document.querySelector('[aria-label="Current page"]')?.value === expected,
    String(value),
    { timeout: 10000 },
  ).catch(() => undefined);
  const actual = await pageInput.inputValue();
  assert(actual === String(value), `${message}: expected page ${value}, got ${actual}.`);
}

async function waitForBooklet(index, count) {
  await page.waitForFunction(
    (text) => document.querySelector(".reader-booklets span")?.textContent === text,
    `Booklet ${index} of ${count}`,
    { timeout: 30000 },
  );
  await page.locator(".pdfViewer canvas").first().waitFor({ timeout: 30000 });
  await page.locator(".reader-status").waitFor({ state: "detached", timeout: 30000 });
}

async function totalPages() {
  const text = await page.locator(".reader-toolbar label span").innerText();
  return Number(text.replace(/[^0-9]/g, ""));
}

let detail = null;
let savedStates = [];
let bookmarkLabel = null;
try {
  const target = await findMultiBookletSet();
  assert(target, "No local set with two or more booklets was found.");
  detail = await apiJson(`/api/sets/${target.id}`);
  const booklets = detail.files.filter((file) => file.kind === "booklet");
  savedStates = (
    await Promise.all(
      booklets.map(async (booklet) => ({
        id: booklet.id,
        state: await apiJson(`/api/booklets/${booklet.id}/reading-state`),
      })),
    )
  ).filter((entry) => entry.state);

  await page.goto(baseUrl, { waitUntil: "networkidle" });
  await page
    .getByLabel("Search number, name, theme, or subtheme")
    .fill(target.set_number);
  await page
    .locator(".set-card")
    .filter({ hasText: target.title })
    .first()
    .click();
  await page.getByRole("heading", { name: `${target.set_number}: ${target.title}` }).waitFor();

  // Start from the first booklet.
  await page.locator(".booklet-picker select").selectOption(String(booklets[0].id));
  await waitForBooklet(1, booklets.length);

  // Keyboard page navigation.
  await pagesArea.focus();
  await page.keyboard.press("Home");
  await expectPage(1, "Home");
  await page.keyboard.press("ArrowRight");
  await expectPage(2, "Right arrow");
  await page.keyboard.press("ArrowLeft");
  await expectPage(1, "Left arrow");
  const pageCount = await totalPages();
  await page.keyboard.press("End");
  await expectPage(pageCount, "End");
  await page.getByRole("button", { name: "Continue to booklet 2" }).waitFor();

  // Page box commits on Enter and reverts an empty value on blur.
  await pageInput.fill("3");
  await pageInput.press("Enter");
  await expectPage(3, "Typed page");
  await pageInput.fill("");
  await pageInput.blur();
  await expectPage(3, "Empty page box");

  // Focus mode.
  await pagesArea.focus();
  await page.keyboard.press("f");
  await page.locator(".reader--focus").waitFor();
  await page.waitForTimeout(500);
  await expectPage(3, "Entering focus mode keeps the page");
  await page.keyboard.press("Escape");
  await page.locator(".reader--focus").waitFor({ state: "detached" });
  await page.waitForTimeout(500);
  await expectPage(3, "Leaving focus mode keeps the page");

  // Bookmarks: add, jump to, rename, delete.
  bookmarkLabel = `reader-test-${Date.now()}`;
  await page.getByLabel("Bookmark label").fill(bookmarkLabel);
  await page.getByRole("button", { name: "Add bookmark for page 3" }).click();
  const bookmark = page.locator(".annotations li").filter({ hasText: bookmarkLabel });
  await bookmark.waitFor();
  await pagesArea.focus();
  await page.keyboard.press("Home");
  await expectPage(1, "Home before bookmark jump");
  await bookmark.locator(".annotation-page").click();
  await expectPage(3, "Bookmark jump");
  await bookmark.getByRole("button", { name: "Rename" }).click();
  const renamed = `${bookmarkLabel}-renamed`;
  await page.getByLabel("Rename bookmark on page 3").fill(renamed);
  await page.getByRole("button", { name: "Save", exact: true }).click();
  const renamedBookmark = page.locator(".annotations li").filter({ hasText: renamed });
  await renamedBookmark.waitFor();
  await renamedBookmark.getByRole("button", { name: "Delete" }).click();
  await renamedBookmark.waitFor({ state: "detached" });
  bookmarkLabel = null;

  // Position is saved immediately when switching booklets.
  await pagesArea.focus();
  await page.keyboard.press("ArrowRight");
  await expectPage(4, "Page before switching");
  await page.keyboard.press("]");
  await waitForBooklet(2, booklets.length);
  await pagesArea.focus();
  await page.keyboard.press("[");
  await waitForBooklet(1, booklets.length);
  await expectPage(4, "Restored position after switching back");

  // The set reopens on the booklet that was read last.
  await page.getByRole("button", { name: "Continue to booklet 2" }).waitFor({ state: "detached" });
  await page.getByRole("button", { name: "Next booklet" }).click();
  await waitForBooklet(2, booklets.length);
  await page.waitForTimeout(1500);
  const reopened = await apiJson(`/api/sets/${target.id}`);
  assert(
    reopened.last_booklet_id === booklets[1].id,
    `Last-read booklet is ${reopened.last_booklet_id}, expected ${booklets[1].id}.`,
  );

  assert(failures.length === 0, `Browser errors:\n${failures.join("\n")}`);
  console.log(
    `Reader checks passed on set ${target.set_number} (${booklets.length} booklets).`,
  );
} finally {
  // Leave the data as it was.
  if (bookmarkLabel && detail) {
    for (const booklet of detail.files.filter((file) => file.kind === "booklet")) {
      const items = await apiJson(`/api/booklets/${booklet.id}/bookmarks`).catch(() => []);
      for (const item of items ?? []) {
        if (item.label.startsWith(bookmarkLabel)) {
          await apiJson(`/api/bookmarks/${item.id}`, { method: "DELETE" }).catch(() => null);
        }
      }
    }
  }
  await page.goto("about:blank").catch(() => undefined);
  savedStates.sort((a, b) => a.state.updated_at.localeCompare(b.state.updated_at));
  for (const { id, state } of savedStates) {
    await apiJson(`/api/booklets/${id}/reading-state`, {
      method: "PUT",
      data: state,
    }).catch(() => null);
  }
  await browser.close();
}
