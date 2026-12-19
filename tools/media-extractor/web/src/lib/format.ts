import type { Quality } from "./api";

export function formatSize(bytes: number | null): string {
  if (!bytes) return "";
  const mb = bytes / 1048576;
  return mb >= 1024 ? `~${(mb / 1024).toFixed(1)} GB` : `~${Math.max(1, Math.round(mb))} MB`;
}

export function formatDuration(seconds: number | null): string {
  if (!seconds) return "";
  const s = Math.round(seconds);
  const h = Math.floor(s / 3600);
  const m = Math.floor((s % 3600) / 60);
  const pad = (n: number) => String(n).padStart(2, "0");
  return h ? `${h}:${pad(m)}:${pad(s % 60)}` : `${m}:${pad(s % 60)}`;
}

const TAGS: Record<number, string> = { 4320: " 8K", 2160: " 4K", 1440: " 2K" };

export function heightLabel(height: number): string {
  return `${height}p${TAGS[height] ?? ""}`;
}

export function qualityLabel(q: Quality): string {
  const parts = [heightLabel(q.height) + (q.fps > 30 ? String(q.fps) : "")];
  if (q.codec) parts.push(q.codec);
  if (q.size) parts.push(formatSize(q.size));
  if (q.locked) parts.push("Premium");
  return parts.join(" · ");
}
