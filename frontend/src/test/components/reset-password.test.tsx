import { beforeEach, describe, expect, it, vi } from "vitest"
import { fireEvent, render, screen, waitFor } from "@/test/test-utils"
import ResetPasswordPage from "@/app/reset-password/page"
import { resetPassword } from "@/lib/api"

vi.mock("@/lib/api", () => ({
  resetPassword: vi.fn(),
}))

const resetMock = vi.mocked(resetPassword)

function setSearch(search: string) {
  window.history.replaceState({}, "", `/${search}`)
}

describe("reset password page", () => {
  beforeEach(() => {
    resetMock.mockReset()
    setSearch("?token=reset-token-123")
  })

  it("redeems the token and links to sign in", async () => {
    resetMock.mockResolvedValue({ id: "u1", email: "user@example.com" })
    render(<ResetPasswordPage />)

    fireEvent.change(screen.getByLabelText(/^new password$/i), {
      target: { value: "new-password-123" },
    })
    fireEvent.change(screen.getByLabelText(/confirm password/i), {
      target: { value: "new-password-123" },
    })
    fireEvent.click(screen.getByRole("button", { name: /reset password/i }))

    await waitFor(() =>
      expect(resetMock).toHaveBeenCalledWith({
        token: "reset-token-123",
        new_password: "new-password-123",
      })
    )
    expect(await screen.findByText(/password updated/i)).toBeInTheDocument()
    expect(screen.getByRole("link", { name: /sign in/i })).toHaveAttribute(
      "href",
      "/signin"
    )
  })

  it("rejects mismatched passwords without calling the API", async () => {
    render(<ResetPasswordPage />)

    fireEvent.change(screen.getByLabelText(/^new password$/i), {
      target: { value: "new-password-123" },
    })
    fireEvent.change(screen.getByLabelText(/confirm password/i), {
      target: { value: "different-password" },
    })
    fireEvent.click(screen.getByRole("button", { name: /reset password/i }))

    expect(await screen.findByRole("alert")).toHaveTextContent(/do not match/i)
    expect(resetMock).not.toHaveBeenCalled()
  })

  it("shows the backend message when the token is invalid", async () => {
    resetMock.mockRejectedValue(new Error("Invalid or expired password reset token."))
    render(<ResetPasswordPage />)

    fireEvent.change(screen.getByLabelText(/^new password$/i), {
      target: { value: "new-password-123" },
    })
    fireEvent.change(screen.getByLabelText(/confirm password/i), {
      target: { value: "new-password-123" },
    })
    fireEvent.click(screen.getByRole("button", { name: /reset password/i }))

    expect(await screen.findByRole("alert")).toHaveTextContent(
      /invalid or expired password reset token/i
    )
  })

  it("does not render the form when the link has no token", () => {
    setSearch("?unexpected=1")
    render(<ResetPasswordPage />)

    expect(screen.getByRole("alert")).toHaveTextContent(/missing its token/i)
    expect(screen.queryByLabelText(/^new password$/i)).not.toBeInTheDocument()
    expect(resetMock).not.toHaveBeenCalled()
  })
})
