import { test, expect, NexusAppPage, mockApi, setMockAuthState, TEST_CONVERSATION } from "./fixtures"

test.describe("Conversation management", () => {
  test.beforeEach(async ({ page }) => {
    await setMockAuthState(page)
  })

  test("starts a new conversation with the backend id", async ({ page }) => {
    const mocks = mockApi(page)
    mocks.route(/\/api\/conversations(\?|$)/, (route) => {
      if (route.request().method() === "POST") {
        return route.fulfill({
          status: 200,
          contentType: "application/json",
          body: JSON.stringify({ ...TEST_CONVERSATION, id: "new-1", title: "Brand new chat" }),
        })
      }
      route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify([TEST_CONVERSATION]),
      })
    })
    await mocks.setup()

    const app = new NexusAppPage(page)
    await app.goto()
    await expect(page.getByRole("complementary").getByText("Project kickoff")).toBeVisible()

    await page.getByRole("button", { name: /New conversation/ }).click()

    await expect(page.getByText("Brand new chat")).toBeVisible()
  })

  test("deletes a conversation and keeps the remaining one", async ({ page }) => {
    const second = { ...TEST_CONVERSATION, id: "conv-101", title: "Security review" }
    const mocks = mockApi(page)
    mocks.route(/\/api\/conversations(\?|$)/, (route) => {
      if (route.request().method() === "POST") {
        return route.fulfill({
          status: 200,
          contentType: "application/json",
          body: JSON.stringify(TEST_CONVERSATION),
        })
      }
      route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify([TEST_CONVERSATION, second]),
      })
    })
    mocks.route(/\/api\/conversations\/conv-101(\?|$)/, (route) => {
      route.fulfill({ status: 204 })
    })
    await mocks.setup()

    const app = new NexusAppPage(page)
    await app.goto()
    await expect(page.getByText("Security review")).toBeVisible()

    // The UI asks before deleting. Confirmation is an in-app dialog, so the
    // destructive button opens it and a second click accepts it.
    await page
      .locator("div.group")
      .filter({ hasText: "Security review" })
      .getByRole("button", { name: "Delete Security review" })
      .click()
    await page.getByTestId("confirm-action").click()

    await expect(page.getByText("Security review")).not.toBeVisible()
    await expect(page.getByRole("complementary").getByText("Project kickoff")).toBeVisible()
  })
})