import { describe, it, expect, vi, afterEach } from "vitest"
import { act, render, screen } from "@/test/test-utils"
import { ScrollReveal } from "@/components/shared/ScrollReveal"

type RevealEntry = Pick<
  IntersectionObserverEntry,
  "target" | "isIntersecting" | "intersectionRatio"
>

class FakeIntersectionObserver {
  static instances: FakeIntersectionObserver[] = []

  readonly callback: IntersectionObserverCallback
  readonly observed = new Set<Element>()
  disconnected = false

  constructor(callback: IntersectionObserverCallback) {
    this.callback = callback
    FakeIntersectionObserver.instances.push(this)
  }

  observe(target: Element) {
    this.observed.add(target)
  }

  unobserve(target: Element) {
    this.observed.delete(target)
  }

  disconnect() {
    this.disconnected = true
    this.observed.clear()
  }

  takeRecords() {
    return []
  }

  emit(...entries: RevealEntry[]) {
    const delivered = entries.filter((entry) => this.observed.has(entry.target))
    act(() => {
      this.callback(
        delivered as IntersectionObserverEntry[],
        {} as IntersectionObserver,
      )
    })
  }
}

function renderScrollReveal() {
  FakeIntersectionObserver.instances = []
  vi.stubGlobal("IntersectionObserver", FakeIntersectionObserver)
  render(
    <>
      <div data-testid="reveal-card" className="sr" />
      <ScrollReveal />
    </>,
  )
  return {
    card: screen.getByTestId("reveal-card"),
    observer: FakeIntersectionObserver.instances[0],
  }
}

afterEach(() => {
  vi.unstubAllGlobals()
})

describe("ScrollReveal", () => {
  it("replays the slow reveal after scrolling away and back", () => {
    const { card, observer } = renderScrollReveal()

    observer.emit({ target: card, isIntersecting: true, intersectionRatio: 0.2 })
    expect(card).toHaveClass("in-view")

    observer.emit({ target: card, isIntersecting: false, intersectionRatio: 0 })
    expect(card).not.toHaveClass("in-view")

    observer.emit({ target: card, isIntersecting: true, intersectionRatio: 0.2 })
    expect(card).toHaveClass("in-view")
  })

  it("keeps revealed content visible while it is only partially leaving", () => {
    const { card, observer } = renderScrollReveal()

    observer.emit({ target: card, isIntersecting: true, intersectionRatio: 0.2 })
    observer.emit({ target: card, isIntersecting: true, intersectionRatio: 0.05 })

    expect(card).toHaveClass("in-view")
  })
})
