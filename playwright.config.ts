import { defineConfig, devices } from "@playwright/test";

const inCI = Boolean(process.env.CI);
const baseURL = "http://127.0.0.1:4173";

export default defineConfig({
  testDir: "tests/e2e",
  forbidOnly: inCI,
  retries: inCI ? 1 : 0,
  reporter: inCI ? [["list"], ["html", { open: "never" }]] : "list",
  use: {
    baseURL,
    channel: "chromium",
    locale: "ja-JP",
    timezoneId: "Asia/Tokyo",
    trace: "retain-on-failure",
    screenshot: "only-on-failure",
  },
  projects: [
    { name: "desktop", use: { ...devices["Desktop Chrome"] } },
    { name: "mobile", use: { ...devices["Pixel 7"] } },
  ],
  webServer: {
    command: "npm run preview -- --host 127.0.0.1 --port 4173 --strictPort",
    url: baseURL,
    reuseExistingServer: false,
  },
});
