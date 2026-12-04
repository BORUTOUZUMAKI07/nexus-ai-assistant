import { describe, it, expect } from "vitest"
import { render, screen, fireEvent } from "@/test/test-utils"
import { MemoryTiersPanel } from "@/features/settings/MemoryTiersPanel"

describe("MemoryTiersPanel", () => {
  it("shows canonical semantic facts by default", async () => {
    render(<MemoryTiersPanel />)

    expect(await screen.findByText("Prefers TypeScript examples")).toBeInTheDocument()
    expect(screen.getByText("Memory tiers")).toBeInTheDocument()
  })

  it("switches between episodes, procedures, working state, and audit", async () => {
    render(<MemoryTiersPanel />)
    await screen.findByText("Prefers TypeScript examples")

    fireEvent.click(screen.getByRole("tab", { name: "Episodes" }))
    expect(
      await screen.findByText(/Debugged a flaky deploy/)
    ).toBeInTheDocument()

    fireEvent.click(screen.getByRole("tab", { name: "Procedures" }))
    expect(await screen.findByText("research-web-search")).toBeInTheDocument()
    expect(screen.getByText("1. web_search")).toBeInTheDocument()

    fireEvent.click(screen.getByRole("tab", { name: "Working" }))
    expect(await screen.findByText(/Ship the memory layer/)).toBeInTheDocument()

    fireEvent.click(screen.getByRole("tab", { name: "Activity" }))
    expect(await screen.findByText("memory.item.created")).toBeInTheDocument()
  })

  it("marks the active tab for assistive tech", async () => {
    render(<MemoryTiersPanel />)
    await screen.findByText("Prefers TypeScript examples")

    const episodes = screen.getByRole("tab", { name: "Episodes" })
    expect(episodes).toHaveAttribute("aria-selected", "false")
    fireEvent.click(episodes)
    expect(episodes).toHaveAttribute("aria-selected", "true")
  })
})
