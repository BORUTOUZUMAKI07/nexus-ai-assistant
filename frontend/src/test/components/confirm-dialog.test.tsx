import { describe, it, expect, vi } from "vitest"
import {
  act,
  cancelAction,
  confirmAction,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@/test/test-utils"
import { useConfirm } from "@/components/ui/confirm-dialog"

/**
 * `useConfirm` replaces the native blocking prompt. Its contract is small but
 * load-bearing: only an explicit confirm may resolve `true`, and every other
 * exit (Cancel, Escape, overlay) must resolve `false` so a destructive mutation
 * never fires on a dismissal.
 */

function DeleteButton({ onResult }: { onResult: (value: boolean) => void }) {
  const confirm = useConfirm()
  return (
    <button
      onClick={async () => {
        onResult(
          await confirm({
            title: "Delete this project?",
            description: "This cannot be undone.",
            confirmLabel: "Delete project",
            destructive: true,
          })
        )
      }}
    >
      Delete
    </button>
  )
}

async function openPrompt(onResult: (value: boolean) => void) {
  render(<DeleteButton onResult={onResult} />)
  fireEvent.click(screen.getByRole("button", { name: "Delete" }))
  const dialog = await screen.findByRole("dialog")
  return dialog
}

describe("in-app confirmation dialog", () => {
  it("labels the prompt and resolves true only when confirmed", async () => {
    const onResult = vi.fn()
    const dialog = await openPrompt(onResult)

    expect(dialog).toHaveAttribute("aria-modal", "true")
    expect(screen.getByRole("heading", { name: "Delete this project?" })).toBeInTheDocument()
    expect(screen.getByText("This cannot be undone.")).toBeInTheDocument()
    expect(screen.getByRole("button", { name: "Delete project" })).toBeInTheDocument()

    await confirmAction()

    await waitFor(() => expect(onResult).toHaveBeenCalledWith(true))
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument())
  })

  it("resolves false when the user cancels", async () => {
    const onResult = vi.fn()
    await openPrompt(onResult)

    await cancelAction()

    await waitFor(() => expect(onResult).toHaveBeenCalledWith(false))
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument()
  })

  it("resolves false when the prompt is dismissed with Escape", async () => {
    const onResult = vi.fn()
    await openPrompt(onResult)

    await act(async () => {
      fireEvent.keyDown(document, { key: "Escape" })
    })

    await waitFor(() => expect(onResult).toHaveBeenCalledWith(false))
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument()
  })
})
