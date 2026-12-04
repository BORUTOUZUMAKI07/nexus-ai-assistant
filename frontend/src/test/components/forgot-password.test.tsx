import { beforeEach, describe, expect, it, vi } from "vitest"
import { fireEvent, render, screen, waitFor } from "@/test/test-utils"
import ForgotPasswordPage from "@/app/forgot-password/page"
import { requestPasswordReset } from "@/lib/api"

vi.mock("@/lib/api", () => ({
  requestPasswordReset: vi.fn(),
}))

const requestMock = vi.mocked(requestPasswordReset)

describe("forgot password page", () => {
  beforeEach(() => {
    requestMock.mockReset()
  })

  it("requests a reset link and shows a neutral confirmation", async () => {
    requestMock.mockResolvedValue(undefined)
    render(<ForgotPasswordPage />)

    fireEvent.change(screen.getByLabelText(/email address/i), {
      target: { value: "user@example.com" },
    })
    fireEvent.click(screen.getByRole("button", { name: /send reset link/i }))

    await waitFor(() =>
      expect(requestMock).toHaveBeenCalledWith("user@example.com")
    )
    expect(
      await screen.findByText(/if an account exists for that email/i)
    ).toBeInTheDocument()
    expect(screen.getByRole("link", { name: /back to sign in/i })).toHaveAttribute(
      "href",
      "/signin"
    )
  })

  it("shows the error when the request fails", async () => {
    requestMock.mockRejectedValue(new Error("Backend unavailable"))
    render(<ForgotPasswordPage />)

    fireEvent.change(screen.getByLabelText(/email address/i), {
      target: { value: "user@example.com" },
    })
    fireEvent.click(screen.getByRole("button", { name: /send reset link/i }))

    expect(await screen.findByRole("alert")).toHaveTextContent(/backend unavailable/i)
    expect(screen.getByRole("button", { name: /send reset link/i })).toBeInTheDocument()
  })
})
