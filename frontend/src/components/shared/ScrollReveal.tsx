"use client";

import { useEffect } from "react";

const REVEAL_THRESHOLD = 0.12;

export function ScrollReveal() {
  useEffect(() => {
    const targets = Array.from(document.querySelectorAll(".sr"));
    if (!targets.length) return;
    const observer = new IntersectionObserver(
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
    targets.forEach((el) => observer.observe(el));
    return () => observer.disconnect();
  }, []);
  return null;
}
