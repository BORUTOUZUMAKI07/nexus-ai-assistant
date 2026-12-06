import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { render, screen, waitFor } from "@/test/test-utils"
import SignInPage from "@/app/signin/page"
import { listOAuthProviders, type OAuthProviderInfo } from "@/lib/api"

/**
 * A session ending is a normal event, not an error. The expiry redirect used to
 * land on the sign-in form with nothing explaining why, and with the OAuth
 * buttons below the password form — so a user who had signed in with a provider
 * was steered toward a password they may not have. These tests pin the calm
 * notice, the provider-first layout, and the fact that the auth probe does not
 * bounce an `?expired=1` visitor straight back into the app.
 */

const { checkAuthMock } = vi.hoisted(() => ({
  checkAuthMock: vi.fn(async () => false),
}))

vi.mock("@/lib/auth", () => ({ checkAuth: checkAuthMock }))

vi.mock("@/lib/api", () => ({
  listOAuthProviders: vi.fn(async (): Promise<OAuthProviderInfo[]> => []),
  registerUser: vi.fn(),
  loginUser: vi.fn(),
  verifyTwoFactor: vi.fn(),
  startOAuthLogin: vi.fn(),
}))

const mockedListOAuthProviders = vi.mocked(listOAuthProviders)

const { routerMock } = vi.hoisted(() => ({
  routerMock: { replace: vi.fn(), push: vi.fn() },
}))

vi.mock("next/navigation", () => ({
  useRouter: () => routerMock,
}))

/** Set the real location so useSyncExternalStore and the expiry effect agree. */
function setSearch(search: string) {
  window.history.replaceState({}, "", `/signin${search}`)
}

describe("sign-in session expiry", () => {
  beforeEach(() => {
    checkAuthMock.mockReset()
    checkAuthMock.mockResolvedValue(false)
    routerMock.replace.mockClear()
    mockedListOAuthProviders.mockReset()
    mockedListOAuthProviders.mockResolvedValue([])
    setSearch("")
  })

  afterEach(() => setSearch(""))

  it("explains an ended session calmly instead of raising an error", async () => {
    setSearch("?expired=1")
    render(<SignInPage />)

    const notice = screen.getByText(/you've been signed out/i)
    expect(notice.closest('[role="status"]')).not.toBeNull()
    // A session ending is not a failure; it must not be announced assertively.
    expect(screen.queryByRole("alert")).toBeNull()

    // Wait for the provider probe to settle so its status region is gone.
    await waitFor(() =>
      expect(screen.queryByText("Loading sign-in options")).toBeNull()
    )
  })

  it("does not bounce an expired visitor back into the app", async () => {
    setSearch("?expired=1")
    checkAuthMock.mockResolvedValue(true)
    render(<SignInPage />)

    await waitFor(() =>
      expect(screen.getByLabelText("Email address")).toBeInTheDocument()
    )
    // The stale access cookie may still be present; the probe must be skipped so
    // it cannot replace the form with a redirect the user cannot escape.
    expect(checkAuthMock).not.toHaveBeenCalled()
    expect(routerMock.replace).not.toHaveBeenCalled()
  })

  it("offers provider sign-in before the password form", async () => {
    mockedListOAuthProviders.mockResolvedValue([
      { name: "google", configured: true },
    ])
    render(<SignInPage />)

    const provider = await screen.findByRole("button", {
      name: /continue with google/i,
    })
    const email = screen.getByLabelText("Email address")

    // DOCUMENT_POSITION_FOLLOWING means `email` comes after `provider`.
    expect(
      provider.compareDocumentPosition(email) & Node.DOCUMENT_POSITION_FOLLOWING
    ).toBeTruthy()
    expect(screen.getByText(/or continue with email/i)).toBeInTheDocument()
  })
})
