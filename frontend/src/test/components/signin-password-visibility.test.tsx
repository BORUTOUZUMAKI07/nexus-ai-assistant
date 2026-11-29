import { describe, expect, it, vi } from "vitest"
import { fireEvent, render, screen } from "@/test/test-utils"
import SignInPage from "@/app/signin/page"

const { routerMock } = vi.hoisted(() => ({
  routerMock: { replace: vi.fn(), push: vi.fn() },
}))

vi.mock("next/navigation", () => ({ useRouter: () => routerMock }))

describe("sign-in password visibility", () => {
  it("toggles the password field without losing what was typed", () => {
    render(<SignInPage />)

    const input = screen.getByLabelText("Password")
    expect(input).toHaveAttribute("type", "password")

    const toggle = screen.getByRole("button", { name: /show password/i })
    expect(toggle).toHaveAttribute("aria-pressed", "false")
    expect(toggle).toHaveAttribute("aria-controls", "signin-password")

    fireEvent.change(input, { target: { value: "correct horse battery staple" } })
    fireEvent.click(toggle)

    expect(input).toHaveAttribute("type", "text")
    expect(input).toHaveValue("correct horse battery staple")
    expect(toggle).toHaveAttribute("aria-pressed", "true")
    expect(
      screen.getByRole("button", { name: /hide password/i }),
    ).toBeInTheDocument()

    fireEvent.click(toggle)

    expect(input).toHaveAttribute("type", "password")
    expect(input).toHaveValue("correct horse battery staple")
    expect(toggle).toHaveAttribute("aria-pressed", "false")
    expect(
      screen.getByRole("button", { name: /show password/i }),
    ).toBeInTheDocument()
  })
})
