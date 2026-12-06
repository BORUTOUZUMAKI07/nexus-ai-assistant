"use client";

import { useEffect } from "react";

const REVEAL_THRESHOLD = 0.12;

/**
 * Progressive scroll reveal for static content.
 *
 * The hidden initial state lives behind `html.reveal-ready`, and that class is
 * added here — only after an IntersectionObserver has actually been created and
 * is observing the targets. It is deliberately *not* tied to the theme script or
 * to `html[data-theme]`: the theme script always runs, so gating on it meant a
 * landing page whose reveal effect never mounted (an error, an old bundle, a
 * browser without IntersectionObserver) was permanently blank. Failing open is
 * the only acceptable failure mode for text.
 */
export function ScrollReveal() {
  useEffect(() => {
    // No observer, no reveal: leave the content visible.
    if (typeof IntersectionObserver !== "function") return;
    const targets = Array.from(document.querySelectorAll(".sr"));
    if (!targets.length) return;

    const root = document.documentElement;
    let observer: IntersectionObserver;
    try {
      observer = new IntersectionObserver(
        (entries) => {
          entries.forEach((entry) => {
            // Keep observing after the first reveal so a later pass re-arms the
            // transition. Reset only at zero intersection, otherwise the element
            // would visibly fade out while it is still on screen.
            if (entry.intersectionRatio >= REVEAL_THRESHOLD) {
              entry.target.classList.add("in-view");
            } else if (entry.intersectionRatio === 0) {
              entry.target.classList.remove("in-view");
            }
          });
        },
        {
          threshold: [0, REVEAL_THRESHOLD],
          rootMargin: "0px 0px -40px 0px",
        }
      );
    } catch {
      // Some environments expose the constructor but refuse to instantiate it.
      // Stay visible rather than hiding content nothing can reveal.
      return;
    }

    root.classList.add("reveal-ready");
    targets.forEach((el) => observer.observe(el));
    return () => {
      observer.disconnect();
      root.classList.remove("reveal-ready");
    };
  }, []);
  return null;
}
