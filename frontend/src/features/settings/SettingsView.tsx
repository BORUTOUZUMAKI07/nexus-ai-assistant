"use client";

import React, { useState, useEffect, useMemo } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";
import {
  Sliders,
  Key,
  Brain,
  Save,
  Trash2,
  CheckCircle2,
  Loader2,
  Plus,
  AlertCircle,
} from "lucide-react";
import {
  updateSettings,
  createMemory,
  deleteMemory,
  addAPIKey,
  deleteAPIKey,
  UserSettings,
  UserMemory,
  APIKey,
} from "@/lib/api";
import {
  useSettingsQuery,
  useMemoriesQuery,
  useAPIKeysQuery,
  settingsKeys,
  mergeAPIKey,
} from "@/lib/queries";
import { AppearanceSettings } from "@/features/settings/AppearanceSettings";
import { IntegrationsSettings } from "@/features/settings/IntegrationsSettings";
import { AgentCapabilities } from "@/features/settings/AgentCapabilities";
import { TwoFactorSettings } from "@/features/settings/TwoFactorSettings";
import { SessionsSettings } from "@/features/settings/SessionsSettings";
import { MemoryTiersPanel } from "@/features/settings/MemoryTiersPanel";
import { useConfirm } from "@/components/ui/confirm-dialog";
import { AUTOMATIC_MODEL_TIERS, MODELS, canonicalModelId, modelDisplayName } from "@/lib/models";

export const SettingsView: React.FC = () => {
  const queryClient = useQueryClient();
  const confirm = useConfirm();
  const settingsQuery = useSettingsQuery();
  const memoriesQuery = useMemoriesQuery();
  const keysQuery = useAPIKeysQuery();

  // The form draft is local state rather than the query cache: this panel is
  // editable, so reading the cache directly would make a half-typed field
  // indistinguishable from saved server state and let a background refetch
  // overwrite unsaved edits.
  const [settings, setSettings] = useState<UserSettings | null>(null);
  const memories = useMemo(
    () => memoriesQuery.data ?? [],
    [memoriesQuery.data]
  );
  const keys = useMemo(() => keysQuery.data ?? [], [keysQuery.data]);

  // The settings dropdown offers the same two models as the sidebar picker, from
  // the single source in `lib/models`, so the "default model" a user saves is a
  // real router group the chat can honor.
  //
  // A stored legacy slug is canonicalised first (`llama-3.3-70b-versatile` ->
  // `complex_reasoning`). Rendering it as-is produced a *third* option reading
  // `llama-3.3-70b-versatile` (measured: `modelDisplayName` has no label for
  // it), beside the two real groups -- an entry that looked like a model the
  // app did not offer. Only a value that cannot be mapped at all is
  // kept as an extra option (labelled as legacy), so a default is never
  // rendered blank or silently rewritten into a different model.
  const modelOptions = useMemo(() => {
    const known = [
      ...MODELS.map((m) => ({
        id: m.id as string,
        name: `${m.name} · ${m.provider}`,
        selectable: true,
      })),
      // Same catalogue the sidebar picker renders, so the two never disagree
      // about how many models exist. Automatic tiers stay visible-but-disabled.
      ...AUTOMATIC_MODEL_TIERS.map((m) => ({
        id: m.id,
        name: `${m.name} · ${m.provider} (automatic)`,
        selectable: false,
      })),
    ];
    const stored = settings?.default_model;
    if (stored && !canonicalModelId(stored)) {
      return [
        ...known,
        {
          id: stored,
          name: `${modelDisplayName(stored) ?? stored} (legacy)`,
          selectable: true,
        },
      ];
    }
    return known;
  }, [settings?.default_model]);

  const [saving, setSaving] = useState(false);
  const [savedNotice, setSavedNotice] = useState(false);
  const [mutationError, setMutationError] = useState<string | null>(null);

  const reportMutationError = (fallback: string, err: unknown) => {
    const detail = err instanceof Error && err.message ? err.message : null;
    const message = detail ? `${fallback}: ${detail}` : fallback;
    setMutationError(message);
    toast.error(message);
  };

  const [memoryContent, setMemoryContent] = useState("");
  const [memoryCategory, setMemoryCategory] = useState("preference");
  const [memoryBusy, setMemoryBusy] = useState(false);
  const [memorySearch, setMemorySearch] = useState("");
  const [memoryFilter, setMemoryFilter] = useState<string>("all");

  const [keyProvider, setKeyProvider] = useState("groq");
  const [keyValue, setKeyValue] = useState("");
  const [keyLabel, setKeyLabel] = useState("");
  const [keyBusy, setKeyBusy] = useState(false);

  // Hydrate the editable draft once the server value arrives. Guarded on
  // `settings === null` so a save (or a later refetch) never clobbers edits.
  useEffect(() => {
    if (settings === null && settingsQuery.data) {
      const hydrated = settingsQuery.data;
      // Normalise a legacy stored default on read, so the select shows the
      // group it actually resolves to and a save writes the canonical id.
      const canonical = canonicalModelId(hydrated.default_model);
      // eslint-disable-next-line react-hooks/set-state-in-effect
      setSettings(
        canonical && canonical !== hydrated.default_model
          ? { ...hydrated, default_model: canonical }
          : hydrated,
      );
    }
  }, [settings, settingsQuery.data]);

  const loading =
    settingsQuery.isPending || memoriesQuery.isPending || keysQuery.isPending;
  const firstError =
    settingsQuery.error ?? memoriesQuery.error ?? keysQuery.error;
  const loadError = firstError
    ? firstError instanceof Error
      ? firstError.message
      : "Could not load settings"
    : null;

  // Named wrapper so the Retry button's `onClick={load}` is unchanged.
  const load = () => {
    void Promise.all([
      settingsQuery.refetch(),
      memoriesQuery.refetch(),
      keysQuery.refetch(),
    ]);
  };

  const patch = (next: Partial<UserSettings>) =>
    setSettings((prev) => (prev ? { ...prev, ...next } : prev));

  const handleSave = async () => {
    if (!settings || saving) return;
    setSaving(true);
    try {
      const updated = await updateSettings({
        system_prompt_override: settings.system_prompt_override,
        default_model: settings.default_model,
        enable_memory: settings.enable_memory,
        enable_tools: settings.enable_tools,
        temperature: settings.temperature,
        max_tokens: settings.max_tokens,
      });
      setSettings(updated);
      // Keep the cache in step with the saved draft so a remount does not show
      // pre-save values (the draft is local and would be re-hydrated from here).
      queryClient.setQueryData(settingsKeys.settings, updated);
      setSavedNotice(true);
      setMutationError(null);
      setTimeout(() => setSavedNotice(false), 2500);
    } catch (err) {
      reportMutationError("Could not save settings", err);
    } finally {
      setSaving(false);
    }
  };

  const handleAddMemory = async () => {
    if (!memoryContent.trim() || memoryBusy) return;
    setMemoryBusy(true);
    try {
      const created = await createMemory({
        content: memoryContent.trim(),
        category: memoryCategory,
      });
      // Prepend to the cache, not a refetch: the response is authoritative and a
      // refetch against the (static) fixture would drop the just-added row.
      queryClient.setQueryData<UserMemory[]>(settingsKeys.memories, (prev) => [
        created,
        ...(prev ?? []),
      ]);
      setMemoryContent("");
      setMutationError(null);
    } catch (err) {
      reportMutationError("Could not add memory", err);
    } finally {
      setMemoryBusy(false);
    }
  };

  const handleDeleteMemory = async (id: string) => {
    const confirmed = await confirm({
      title: "Delete this memory?",
      description:
        "The assistant will no longer recall it in future conversations. This cannot be undone.",
      confirmLabel: "Delete memory",
      destructive: true,
    });
    if (!confirmed) return;
    try {
      await deleteMemory(id);
      queryClient.setQueryData<UserMemory[]>(settingsKeys.memories, (prev) =>
        (prev ?? []).filter((m) => m.id !== id)
      );
    } catch (err) {
      reportMutationError("Could not delete memory", err);
    }
  };

  const handleAddKey = async () => {
    if (!keyValue.trim() || keyBusy) return;
    setKeyBusy(true);
    try {
      const created = await addAPIKey({
        provider: keyProvider,
        key_value: keyValue.trim(),
        label: keyLabel.trim() || null,
      });
      // The backend upserts by (user, provider) and returns the existing row's
      // id, so this must replace rather than append — see `mergeAPIKey`.
      queryClient.setQueryData<APIKey[]>(settingsKeys.keys, (prev) =>
        mergeAPIKey(prev, created)
      );
      setKeyValue("");
      setKeyLabel("");
      setMutationError(null);
    } catch (err) {
      reportMutationError("Could not add API key", err);
    } finally {
      setKeyBusy(false);
    }
  };

  const handleDeleteKey = async (id: string) => {
    const confirmed = await confirm({
      title: "Delete this API key?",
      description:
        "Requests using it fail immediately. This cannot be undone.",
      confirmLabel: "Delete key",
      destructive: true,
    });
    if (!confirmed) return;
    try {
      await deleteAPIKey(id);
      queryClient.setQueryData<APIKey[]>(settingsKeys.keys, (prev) =>
        (prev ?? []).filter((k) => k.id !== id)
      );
    } catch (err) {
      reportMutationError("Could not delete API key", err);
    }
  };

  if (loading) {
    return (
      <div className="flex-1 flex items-center justify-center gap-2 text-sm text-[var(--text-muted)]">
        <Loader2 className="w-4 h-4 animate-spin" />
        Loading settings…
      </div>
    );
  }

  if (loadError) {
    return (
      <div className="flex-1 flex flex-col items-center justify-center gap-3 p-8">
        <AlertCircle className="w-5 h-5 text-[var(--status-danger)]" />
        <p className="text-sm text-[var(--text-muted)]">{loadError}</p>
        <button
          onClick={load}
          className="rounded-lg border border-[var(--border-subtle)] px-3 py-1.5 text-xs text-[var(--text-secondary)] hover:text-[var(--text-primary)] transition-colors"
        >
          Retry
        </button>
      </div>
    );
  }

  // Computed filtered memories
  const filteredMemories = memories.filter((m) => {
    const matchesFilter = memoryFilter === "all" || m.category === memoryFilter;
    const matchesSearch = !memorySearch ||
      m.content.toLowerCase().includes(memorySearch.toLowerCase()) ||
      m.category.toLowerCase().includes(memorySearch.toLowerCase());
    return matchesFilter && matchesSearch;
  });

  return (
    <div className="w-full flex-1 overflow-y-auto max-w-4xl mx-auto space-y-8 p-4 sm:p-8">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="min-w-0">
          <h2 className="text-xl font-semibold tracking-tight text-[var(--text-primary)] flex items-center gap-2">
            <Sliders className="w-5 h-5 text-[var(--accent-ink)]" /> Settings
          </h2>
          <p className="text-xs text-[var(--text-muted)] mt-1">
            Agent configuration, Bring-Your-Own-Key providers, and persistent
            memories.
          </p>
        </div>
        <button
          onClick={handleSave}
          disabled={saving}
          className="flex items-center gap-2 px-4 py-2 rounded-lg bg-[var(--accent)] hover:bg-[var(--accent-hover)] disabled:opacity-50 text-[var(--accent-foreground)] text-xs font-semibold shadow-sm transition-all"
        >
          {savedNotice ? (
            <CheckCircle2 className="w-4 h-4 text-[var(--accent-foreground)]" />
          ) : saving ? (
            <Loader2 className="w-4 h-4 animate-spin" />
          ) : (
            <Save className="w-4 h-4" />
          )}
          <span>{savedNotice ? "Saved" : "Save changes"}</span>
        </button>
      </div>

      {mutationError && (
        <div role="alert" aria-live="assertive" className="flex items-start gap-2 rounded-lg border border-[var(--status-danger)]/40 bg-[var(--status-danger)]/10 px-3 py-2 text-xs text-[var(--status-danger)]">
          <AlertCircle className="h-4 w-4 shrink-0" aria-hidden="true" />
          <span className="min-w-0 break-words">{mutationError}</span>
        </div>
      )}

      {/* Appearance — client-side, applies instantly */}
      <AppearanceSettings />

      {/* Agent configuration */}
      <div className="glass-panel p-6 space-y-4">
        <h3 className="text-sm font-medium text-[var(--text-primary)] border-b border-[var(--border-subtle)] pb-2">
          Agent configuration
        </h3>

        <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
          <div>
            <label className="text-[11px] font-medium text-[var(--text-secondary)] block mb-1.5">
              Default model
            </label>
            <select
              value={
                canonicalModelId(settings?.default_model) ??
                settings?.default_model ??
                ""
              }
              onChange={(e) => patch({ default_model: e.target.value })}
              className="w-full rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-main)] px-3 py-2 text-xs text-[var(--text-primary)] outline-none focus:border-[var(--accent)]"
            >
              {modelOptions.map((m) => (
                <option key={m.id} value={m.id} disabled={!m.selectable}>
                  {m.name}
                </option>
              ))}
            </select>
          </div>

          <div>
            <label className="text-[11px] font-medium text-[var(--text-secondary)] block mb-1.5">
              Temperature
            </label>
            <input
              type="number"
              min={0}
              max={2}
              step={0.1}
              value={settings?.temperature ?? 0.7}
              onChange={(e) =>
                patch({ temperature: Number(e.target.value) })
              }
              className="w-full rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-main)] px-3 py-2 text-xs text-[var(--text-primary)] outline-none focus:border-[var(--accent)] font-mono"
            />
          </div>
        </div>

        <div>
          <label className="text-[11px] font-medium text-[var(--text-secondary)] block mb-1.5">
            Global system instructions
          </label>
          <textarea
            rows={3}
            value={settings?.system_prompt_override ?? ""}
            onChange={(e) => patch({ system_prompt_override: e.target.value })}
            placeholder="Optional instructions applied to every conversation."
            className="w-full rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-main)] p-3 text-xs text-[var(--text-primary)] outline-none focus:border-[var(--accent)] leading-relaxed resize-none placeholder:text-[var(--text-faint)]"
          />
        </div>

        <div className="flex flex-wrap gap-4 pt-1">
          {(
            [
              ["enable_memory", "Persistent memory"],
              ["enable_tools", "Agent tools"],
            ] as const
          ).map(([field, label]) => (
            <label
              key={field}
              className="flex items-center gap-2 text-xs text-[var(--text-secondary)] cursor-pointer"
            >
              <input
                type="checkbox"
                checked={Boolean(settings?.[field])}
                onChange={(e) => patch({ [field]: e.target.checked })}
                className="w-3.5 h-3.5 rounded border border-[var(--border-subtle)] bg-[var(--bg-main)] accent-[var(--accent)]"
              />
              {label}
            </label>
          ))}
        </div>
      </div>

      {/* BYOK API keys */}
      <div className="glass-panel p-6 space-y-4">
        <h3 className="text-sm font-medium text-[var(--text-primary)] flex items-center gap-2 border-b border-[var(--border-subtle)] pb-2">
          <Key className="w-4 h-4 text-[var(--accent-ink)]" /> Bring-Your-Own-Key
          providers
        </h3>
        <p className="text-xs text-[var(--text-muted)]">
          Add provider keys to use alongside the built-in free tier. Keys are
          stored encrypted and only a preview is ever shown.
        </p>

        <div className="grid grid-cols-1 md:grid-cols-4 gap-2">
          <select
            value={keyProvider}
            onChange={(e) => setKeyProvider(e.target.value)}
            className="rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-main)] px-3 py-2 text-xs text-[var(--text-primary)] outline-none focus:border-[var(--accent)]"
          >
            <option value="groq">Groq</option>
            <option value="openrouter">OpenRouter</option>
            <option value="firecrawl">Firecrawl</option>
            <option value="e2b">E2B</option>
          </select>
          <input
            type="password"
            value={keyValue}
            onChange={(e) => setKeyValue(e.target.value)}
            placeholder="Provider API key"
            className="md:col-span-2 rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-main)] px-3 py-2 text-xs text-[var(--text-primary)] outline-none focus:border-[var(--accent)] font-mono placeholder:text-[var(--text-faint)]"
          />
          <button
            onClick={handleAddKey}
            disabled={keyBusy || !keyValue.trim()}
            className="flex items-center justify-center gap-1.5 rounded-lg bg-[var(--accent)] hover:bg-[var(--accent-hover)] disabled:opacity-40 px-3 py-2 text-xs font-semibold text-[var(--accent-foreground)] shadow-sm transition-colors"
          >
            {keyBusy ? (
              <Loader2 className="w-3.5 h-3.5 animate-spin" />
            ) : (
              <Plus className="w-3.5 h-3.5" />
            )}
            Add key
          </button>
        </div>

        {keys.length > 0 && (
          <div className="space-y-2">
            {keys.map((k) => (
              <div
                key={k.id}
                className="flex items-center justify-between rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-main)] px-3 py-2 text-xs"
              >
                <div className="flex items-center gap-2 min-w-0">
                  <span className="font-mono text-[var(--accent-ink)]">
                    {k.provider}
                  </span>
                  {k.label && (
                    <span className="text-[var(--text-muted)] truncate">
                      {k.label}
                    </span>
                  )}
                  <span className="font-mono text-[var(--text-faint)]">
                    {k.key_preview}
                  </span>
                </div>
                <div className="flex items-center gap-2 shrink-0">
                  <span
                    className={`flex items-center gap-1 text-[10px] font-mono ${
                      k.is_active
                        ? "text-[var(--status-success)]"
                        : "text-[var(--status-danger)]"
                    }`}
                  >
                    <CheckCircle2 className="w-3 h-3" />
                    {k.is_active ? "active" : "inactive"}
                  </span>
                  <button
                    onClick={() => handleDeleteKey(k.id)}
                    className="text-[var(--text-faint)] hover:text-[var(--status-danger)] p-1 transition-colors"
                    title="Delete API key"
                  >
                    <Trash2 className="w-3.5 h-3.5" />
                  </button>
                </div>
              </div>
            ))}
          </div>
        )}
      </div>

      {/* Account security: TOTP enrollment and revocation */}
      <TwoFactorSettings />

      {/* Account security: active sign-ins and per-device revocation */}
      <SessionsSettings />

      {/* Organizations + webhooks — the API surface with a UI at last */}
      <IntegrationsSettings />

      {/* Tools + skills the agent actually runs with */}
      <AgentCapabilities />

      {/* Canonical four-tier memory: semantic, episodic, procedural, working. */}
      <MemoryTiersPanel />

      {/* Persistent memories */}
      <div className="glass-panel p-6 space-y-4">
        <h3 className="text-sm font-medium text-[var(--text-primary)] flex items-center gap-2 border-b border-[var(--border-subtle)] pb-2">
          <Brain className="w-4 h-4 text-[var(--accent-ink)]" /> Persistent memories
          {memories.length > 0 && (
            <span className="ml-auto text-[10px] font-mono px-2 py-0.5 rounded-full bg-[var(--accent-soft)] text-[var(--accent-ink)] border border-[var(--accent)]/30">
              {memories.length} active
            </span>
          )}
        </h3>
        <p className="text-xs text-[var(--text-muted)]">
          Facts and preferences Nexus remembers across conversations.
        </p>

        <div className="grid grid-cols-1 md:grid-cols-4 gap-2">
          <select
            value={memoryCategory}
            onChange={(e) => setMemoryCategory(e.target.value)}
            className="rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-main)] px-3 py-2 text-xs text-[var(--text-primary)] outline-none focus:border-[var(--accent)]"
          >
            <option value="preference">Preference</option>
            <option value="role">Role</option>
            <option value="fact">Fact</option>
            <option value="skill">Skill</option>
          </select>
          <input
            value={memoryContent}
            onChange={(e) => setMemoryContent(e.target.value)}
            onKeyDown={(e) => e.key === "Enter" && handleAddMemory()}
            placeholder="E.g. Always respond with TypeScript examples"
            className="md:col-span-2 rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-main)] px-3 py-2 text-xs text-[var(--text-primary)] outline-none focus:border-[var(--accent)] placeholder:text-[var(--text-faint)]"
          />
          <button
            onClick={handleAddMemory}
            disabled={memoryBusy || !memoryContent.trim()}
            className="flex items-center justify-center gap-1.5 rounded-lg border border-[var(--border-subtle)] px-3 py-2 text-xs text-[var(--text-secondary)] hover:text-[var(--text-primary)] hover:border-[var(--border-strong)] disabled:opacity-40 transition-colors"
          >
            {memoryBusy ? (
              <Loader2 className="w-3.5 h-3.5 animate-spin" />
            ) : (
              <Plus className="w-3.5 h-3.5" />
            )}
            Add
          </button>
        </div>

        {/* Search + Category filter pills */}
        {memories.length > 0 && (
          <div className="space-y-2">
            <input
              value={memorySearch}
              onChange={(e) => setMemorySearch(e.target.value)}
              placeholder="Search memories…"
              className="w-full rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-main)] px-3 py-2 text-xs text-[var(--text-primary)] outline-none focus:border-[var(--accent)] placeholder:text-[var(--text-faint)]"
            />
            <div className="flex flex-wrap gap-1.5">
              {["all", "preference", "role", "fact", "skill"].map((cat) => (
                <button
                  key={cat}
                  type="button"
                  onClick={() => setMemoryFilter(cat)}
                  className={`px-2.5 py-1 rounded-full text-[10px] font-medium uppercase tracking-wide transition-colors ${
                    memoryFilter === cat
                      ? "bg-[var(--accent)] text-[var(--accent-foreground)]"
                      : "bg-[var(--bg-main)] border border-[var(--border-subtle)] text-[var(--text-muted)] hover:text-[var(--text-primary)]"
                  }`}
                >
                  {cat}
                  {cat !== "all" && (
                    <span className="ml-1 opacity-60">
                      ({memories.filter((m) => m.category === cat).length})
                    </span>
                  )}
                </button>
              ))}
            </div>
          </div>
        )}

        {filteredMemories.length === 0 ? (
          <p className="text-xs text-[var(--text-muted)]">
            {memorySearch || memoryFilter !== "all" ? "No memories match your filter." : "No memories stored yet."}
          </p>
        ) : (
          <div className="space-y-2">
            {filteredMemories.map((m) => (
              <div
                key={m.id}
                className="p-3 rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-main)] flex items-center justify-between text-xs"
              >
                <div className="min-w-0">
                  <span className="text-[9px] uppercase px-1.5 py-0.5 rounded bg-[var(--accent-soft)] text-[var(--accent-ink)] font-mono mr-2">
                    {m.category}
                  </span>
                  <span className="text-[var(--text-secondary)]">{m.content}</span>
                </div>
                <button
                  onClick={() => handleDeleteMemory(m.id)}
                  className="text-[var(--text-faint)] hover:text-[var(--status-danger)] p-1 transition-colors"
                  title="Delete memory"
                >
                  <Trash2 className="w-3.5 h-3.5" />
                </button>
              </div>
            ))}
          </div>
        )}
      </div>
    </div>
  );
};