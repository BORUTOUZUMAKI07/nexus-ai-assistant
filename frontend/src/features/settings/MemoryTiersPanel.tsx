"use client";

import React, { useMemo, useState } from "react";
import {
  AlertCircle,
  BrainCircuit,
  Clock,
  Layers,
  ListChecks,
  Loader2,
} from "lucide-react";
import {
  useMemoryAuditQuery,
  useMemoryEpisodesQuery,
  useMemoryItemsQuery,
  useMemoryProceduresQuery,
  useMemoryWorkingSetsQuery,
} from "@/lib/queries";
import type {
  CanonicalMemoryAuditEntry,
  CanonicalMemoryEpisode,
  CanonicalMemoryItem,
  CanonicalMemoryProcedure,
  CanonicalMemoryWorkingSet,
} from "@/lib/api";

type MemoryTab = "items" | "episodes" | "procedures" | "working" | "audit";

const TABS: { id: MemoryTab; label: string }[] = [
  { id: "items", label: "Semantic" },
  { id: "episodes", label: "Episodes" },
  { id: "procedures", label: "Procedures" },
  { id: "working", label: "Working" },
  { id: "audit", label: "Activity" },
];

function formatWhen(value: string | null): string {
  if (!value) return "—";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  return date.toLocaleString();
}

function EmptyState({ children }: { children: React.ReactNode }) {
  return <p className="text-xs text-[var(--text-muted)]">{children}</p>;
}

function Card({ children }: { children: React.ReactNode }) {
  return (
    <div className="rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-main)] px-3 py-2 text-xs">
      {children}
    </div>
  );
}

function StatusBadge({ status }: { status: string }) {
  return (
    <span className="rounded bg-[var(--accent-soft)] px-1.5 py-0.5 font-mono text-[9px] uppercase text-[var(--accent-ink)]">
      {status}
    </span>
  );
}

function ItemsList({ items }: { items: CanonicalMemoryItem[] }) {
  if (items.length === 0) return <EmptyState>No semantic facts stored yet.</EmptyState>;
  return (
    <div className="space-y-2">
      {items.map((item) => (
        <Card key={item.id}>
          <div className="flex flex-wrap items-center gap-2">
            <span className="rounded bg-[var(--accent-soft)] px-1.5 py-0.5 font-mono text-[9px] uppercase text-[var(--accent-ink)]">
              {item.category}
            </span>
            <StatusBadge status={item.status} />
            <span className="font-mono text-[10px] text-[var(--text-faint)]">
              confidence {item.confidence.toFixed(2)}
            </span>
            <span className="ml-auto font-mono text-[10px] text-[var(--text-faint)]">
              {formatWhen(item.created_at)}
            </span>
          </div>
          <p className="mt-1.5 break-words text-[var(--text-secondary)]">{item.content}</p>
        </Card>
      ))}
    </div>
  );
}

function EpisodesList({ episodes }: { episodes: CanonicalMemoryEpisode[] }) {
  if (episodes.length === 0) return <EmptyState>No compacted episodes stored yet.</EmptyState>;
  return (
    <div className="space-y-2">
      {episodes.map((episode) => (
        <Card key={episode.id}>
          <div className="flex flex-wrap items-center gap-2">
            <StatusBadge status={episode.status} />
            {episode.conversation_id && (
              <span className="truncate font-mono text-[10px] text-[var(--text-faint)]">
                conversation {episode.conversation_id}
              </span>
            )}
            <span className="ml-auto font-mono text-[10px] text-[var(--text-faint)]">
              {formatWhen(episode.created_at)}
            </span>
          </div>
          <p className="mt-1.5 whitespace-pre-wrap break-words text-[var(--text-secondary)]">
            {episode.summary}
          </p>
        </Card>
      ))}
    </div>
  );
}

function ProceduresList({ procedures }: { procedures: CanonicalMemoryProcedure[] }) {
  if (procedures.length === 0) {
    return (
      <EmptyState>
        No learned procedures yet. A procedure is learned only after a turn uses two or
        more distinct tools.
      </EmptyState>
    );
  }
  return (
    <div className="space-y-2">
      {procedures.map((procedure) => (
        <Card key={procedure.id}>
          <div className="flex flex-wrap items-center gap-2">
            <span className="font-mono text-[11px] text-[var(--accent-ink)]">
              {procedure.name}
            </span>
            <StatusBadge status={procedure.status} />
            <span className="font-mono text-[10px] text-[var(--text-faint)]">
              {procedure.success_count} ok / {procedure.failure_count} failed
            </span>
            <span className="ml-auto font-mono text-[10px] text-[var(--text-faint)]">
              {formatWhen(procedure.updated_at)}
            </span>
          </div>
          {procedure.trigger && (
            <p className="mt-1.5 break-words text-[var(--text-secondary)]">
              Trigger: {procedure.trigger}
            </p>
          )}
          <ol className="mt-1.5 list-decimal space-y-0.5 pl-4 text-[var(--text-muted)]">
            {procedure.steps.map((step, index) => (
              <li key={`${procedure.id}-${index}`}>{step}</li>
            ))}
          </ol>
        </Card>
      ))}
    </div>
  );
}

function WorkingList({ sets }: { sets: CanonicalMemoryWorkingSet[] }) {
  if (sets.length === 0) return <EmptyState>No working state stored yet.</EmptyState>;
  return (
    <div className="space-y-2">
      {sets.map((set) => (
        <Card key={set.id}>
          <div className="flex flex-wrap items-center gap-2">
            <StatusBadge status={set.status} />
            <span className="truncate font-mono text-[10px] text-[var(--text-faint)]">
              conversation {set.conversation_id}
            </span>
            <span className="ml-auto font-mono text-[10px] text-[var(--text-faint)]">
              {formatWhen(set.updated_at)}
            </span>
          </div>
          {set.goal && (
            <p className="mt-1.5 break-words text-[var(--text-secondary)]">
              Goal: {set.goal}
            </p>
          )}
          {set.open_questions.length > 0 && (
            <p className="mt-1 break-words text-[var(--text-muted)]">
              Open questions: {set.open_questions.join("; ")}
            </p>
          )}
          {set.artifacts.length > 0 && (
            <p className="mt-1 break-words text-[var(--text-muted)]">
              Artifacts: {set.artifacts.join(", ")}
            </p>
          )}
        </Card>
      ))}
    </div>
  );
}

function AuditList({ entries }: { entries: CanonicalMemoryAuditEntry[] }) {
  if (entries.length === 0) return <EmptyState>No memory mutations recorded yet.</EmptyState>;
  return (
    <div className="space-y-2">
      {entries.map((entry) => (
        <Card key={entry.id}>
          <div className="flex flex-wrap items-center gap-2">
            <span className="font-mono text-[11px] text-[var(--accent-ink)]">
              {entry.action}
            </span>
            <span className="rounded border border-[var(--border-subtle)] px-1.5 py-0.5 font-mono text-[9px] text-[var(--text-muted)]">
              {entry.target_kind}
            </span>
            <span className="font-mono text-[10px] text-[var(--text-faint)]">
              by {entry.actor}
            </span>
            <span className="ml-auto font-mono text-[10px] text-[var(--text-faint)]">
              {formatWhen(entry.created_at)}
            </span>
          </div>
          {entry.target_id && (
            <p className="mt-1 truncate font-mono text-[10px] text-[var(--text-faint)]">
              {entry.target_id}
            </p>
          )}
        </Card>
      ))}
    </div>
  );
}

export const MemoryTiersPanel: React.FC = () => {
  const [tab, setTab] = useState<MemoryTab>("items");

  const itemsQuery = useMemoryItemsQuery(tab === "items");
  const episodesQuery = useMemoryEpisodesQuery(undefined, tab === "episodes");
  const proceduresQuery = useMemoryProceduresQuery(tab === "procedures");
  const workingQuery = useMemoryWorkingSetsQuery(tab === "working");
  const auditQuery = useMemoryAuditQuery(tab === "audit");

  const activeQuery = useMemo(() => {
    switch (tab) {
      case "items":
        return itemsQuery;
      case "episodes":
        return episodesQuery;
      case "procedures":
        return proceduresQuery;
      case "working":
        return workingQuery;
      case "audit":
        return auditQuery;
    }
  }, [tab, itemsQuery, episodesQuery, proceduresQuery, workingQuery, auditQuery]);

  const count =
    tab === "items"
      ? itemsQuery.data?.length
      : tab === "episodes"
        ? episodesQuery.data?.length
        : tab === "procedures"
          ? proceduresQuery.data?.length
          : tab === "working"
            ? workingQuery.data?.length
            : auditQuery.data?.length;

  return (
    <div className="glass-panel space-y-4 p-6">
      <h3 className="flex items-center gap-2 border-b border-[var(--border-subtle)] pb-2 text-sm font-medium text-[var(--text-primary)]">
        <BrainCircuit className="h-4 w-4 text-[var(--accent-ink)]" /> Memory tiers
        {typeof count === "number" && (
          <span className="ml-auto rounded-full border border-[var(--accent)]/30 bg-[var(--accent-soft)] px-2 py-0.5 font-mono text-[10px] text-[var(--accent-ink)]">
            {count} {tab === "audit" ? "events" : "rows"}
          </span>
        )}
      </h3>
      <p className="text-xs text-[var(--text-muted)]">
        The durable system of record behind the assistant: semantic facts, past
        episodes, learned procedures, per-conversation working state, and the
        append-only mutation log.
      </p>

      <div role="tablist" aria-label="Memory tiers" className="flex flex-wrap gap-1.5">
        {TABS.map((entry) => {
          const selected = entry.id === tab;
          return (
            <button
              key={entry.id}
              role="tab"
              type="button"
              id={`memory-tab-${entry.id}`}
              aria-selected={selected}
              aria-controls={`memory-panel-${entry.id}`}
              onClick={() => setTab(entry.id)}
              className={`rounded-full px-2.5 py-1 text-[11px] font-medium transition-colors ${
                selected
                  ? "bg-[var(--accent)] text-[var(--accent-foreground)]"
                  : "border border-[var(--border-subtle)] bg-[var(--bg-main)] text-[var(--text-muted)] hover:text-[var(--text-primary)]"
              }`}
            >
              {entry.label}
            </button>
          );
        })}
      </div>

      <div
        role="tabpanel"
        id={`memory-panel-${tab}`}
        aria-labelledby={`memory-tab-${tab}`}
        className="space-y-2"
      >
        {activeQuery.isPending ? (
          <p className="flex items-center gap-2 text-xs text-[var(--text-muted)]">
            <Loader2 className="h-3.5 w-3.5 animate-spin" /> Loading {tab} memory…
          </p>
        ) : activeQuery.error ? (
          <p
            role="alert"
            className="flex items-start gap-2 text-xs text-[var(--status-danger)]"
          >
            <AlertCircle className="mt-0.5 h-3.5 w-3.5 shrink-0" />
            <span>{activeQuery.error instanceof Error ? activeQuery.error.message : "Could not load memory."}</span>
          </p>
        ) : (
          <>
            {tab === "items" && <ItemsList items={itemsQuery.data ?? []} />}
            {tab === "episodes" && <EpisodesList episodes={episodesQuery.data ?? []} />}
            {tab === "procedures" && (
              <ProceduresList procedures={proceduresQuery.data ?? []} />
            )}
            {tab === "working" && <WorkingList sets={workingQuery.data ?? []} />}
            {tab === "audit" && <AuditList entries={auditQuery.data ?? []} />}
          </>
        )}
      </div>

      <div className="flex flex-wrap items-center gap-3 border-t border-[var(--border-subtle)] pt-3 text-[10px] text-[var(--text-faint)]">
        <span className="flex items-center gap-1">
          <Layers className="h-3 w-3" /> Semantic mirrors mem0 for durability
        </span>
        <span className="flex items-center gap-1">
          <Clock className="h-3 w-3" /> Working sets expire automatically
        </span>
        <span className="flex items-center gap-1">
          <ListChecks className="h-3 w-3" /> Audit is append-only
        </span>
      </div>
    </div>
  );
};
