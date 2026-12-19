import type { FileInfo, Op, Preset } from "../../lib/converter";
import { Check, Field, inputCls, Segmented, Select } from "./ui";

export const OPS: { value: Op; label: string }[] = [
  { value: "convert", label: "Convert" },
  { value: "compress", label: "Compress to size" },
  { value: "trim", label: "Trim" },
  { value: "audio", label: "Extract audio" },
  { value: "gif", label: "Make GIF" },
];

export interface OptState {
  convert: {
    preset: string;
    encoder: "hardware" | "software";
    quality: number;
    height: string;
    fps: string;
    audioBitrate: string;
    keepAudio: boolean;
    bitrate: string;
    sampleRate: string;
  };
  compress: { targetMb: string; preset: "mp4-h264" | "mp4-hevc"; audioKbps: string; twoPass: boolean };
  trim: { mode: "fast" | "precise" };
  audio: { format: string; bitrate: string };
  gif: { format: "gif" | "webp" | "mp4"; fps: string; width: string; loop: boolean; quality: "high" | "small" };
}

export const DEFAULT_OPTS: OptState = {
  convert: {
    preset: "mp4-h264",
    encoder: "hardware",
    quality: 70,
    height: "",
    fps: "",
    audioBitrate: "",
    keepAudio: true,
    bitrate: "",
    sampleRate: "",
  },
  compress: { targetMb: "25", preset: "mp4-h264", audioKbps: "", twoPass: true },
  trim: { mode: "fast" },
  audio: { format: "copy", bitrate: "" },
  gif: { format: "gif", fps: "15", width: "480", loop: true, quality: "high" },
};

const LOSSLESS_AUDIO = new Set(["flac", "wav", "alac"]);

const HEIGHTS = [
  { value: "", label: "Original" },
  ...[2160, 1440, 1080, 720, 480, 360].map((h) => ({ value: String(h), label: `${h}p` })),
];
const FPS = [{ value: "", label: "Original" }, ...[60, 30, 24].map((f) => ({ value: String(f), label: `${f} fps` }))];
const KBPS = (def: string) => [
  { value: "", label: def },
  ...[64, 96, 128, 160, 192, 256, 320].map((k) => ({ value: String(k), label: `${k} kbps` })),
];
const RATES = [
  { value: "", label: "Original" },
  { value: "44100", label: "44.1 kHz" },
  { value: "48000", label: "48 kHz" },
];

export function presetById(presets: Preset[], id: string): Preset | undefined {
  return presets.find((p) => p.id === id);
}

/** Which files a given op/options can run on (the rest are skipped with a reason). */
export function needsOf(op: Op, opts: OptState, presets: Preset[]): "video" | "audio" | "any" {
  if (op === "compress" || op === "gif") return "video";
  if (op === "audio") return "audio";
  if (op === "convert") {
    const g = presetById(presets, opts.convert.preset)?.group;
    if (g === "Video") return "video";
    if (g === "Audio") return "audio";
  }
  return "any";
}

export function fileFits(f: FileInfo, need: "video" | "audio" | "any"): boolean {
  if (f.error) return false;
  if (need === "video") return Boolean(f.video) && f.kind !== "audio";
  if (need === "audio") return Boolean(f.audio);
  return true;
}

const num = (s: string) => (s === "" ? null : Number(s));

/** Options object for the JobSpec, or an error string. Only keys the op knows. */
export function buildOptions(
  op: Op,
  s: OptState,
  presets: Preset[],
  hardware: boolean,
): Record<string, unknown> | string {
  switch (op) {
    case "convert": {
      const c = s.convert;
      const p = presetById(presets, c.preset);
      if (!p) return "Choose a preset.";
      const o: Record<string, unknown> = { preset: p.id };
      if (p.group === "Video") {
        if (p.hardware) o.encoder = hardware ? c.encoder : "software";
        o.quality = c.quality;
        o.height = num(c.height);
        o.fps = num(c.fps);
        o.audio = c.keepAudio;
        if (c.keepAudio) o.audio_bitrate = num(c.audioBitrate);
      } else if (p.group === "Audio") {
        if (!LOSSLESS_AUDIO.has(p.id)) o.bitrate = num(c.bitrate);
        o.sample_rate = num(c.sampleRate);
      }
      return o;
    }
    case "compress": {
      const c = s.compress;
      const mb = Number(c.targetMb);
      if (!c.targetMb.trim() || !Number.isFinite(mb) || mb <= 0) return "Enter a target size in MB.";
      const o: Record<string, unknown> = { target_mb: mb, preset: c.preset, two_pass: c.twoPass };
      if (c.audioKbps) o.audio_kbps = Number(c.audioKbps);
      return o;
    }
    case "trim":
      return { mode: s.trim.mode };
    case "audio": {
      const a = s.audio;
      const o: Record<string, unknown> = { format: a.format };
      if (a.format !== "copy" && !LOSSLESS_AUDIO.has(a.format) && a.bitrate) o.bitrate = Number(a.bitrate);
      return o;
    }
    case "gif": {
      const g = s.gif;
      const fps = Number(g.fps);
      const width = Number(g.width);
      if (!Number.isFinite(fps) || fps <= 0 || fps > 60) return "Frame rate must be between 1 and 60.";
      if (!Number.isInteger(width) || width < 16 || width > 3840) return "Width must be a whole number of pixels (16–3840).";
      const o: Record<string, unknown> = { format: g.format, fps, width };
      if (g.format !== "mp4") o.loop = g.loop;
      if (g.format === "gif") o.quality = g.quality;
      return o;
    }
  }
}

interface Props {
  op: Op;
  setOp: (op: Op) => void;
  opts: OptState;
  setOpts: (fn: (s: OptState) => OptState) => void;
  presets: Preset[];
  hardware: boolean;
}

export default function OpOptions({ op, setOp, opts, setOpts, presets, hardware }: Props) {
  const set = <K extends keyof OptState>(key: K, patch: Partial<OptState[K]>) =>
    setOpts((s) => ({ ...s, [key]: { ...s[key], ...patch } }));

  const groups = (["Video", "Audio", "Remux"] as const).map((g) => ({ g, items: presets.filter((p) => p.group === g) }));
  const audioPresets = presets.filter((p) => p.group === "Audio");

  return (
    <div className="space-y-4">
      <Segmented label="Operation" value={op} onChange={setOp} options={OPS} />

      {op === "convert" && (
        <ConvertOptions opts={opts} set={set} groups={groups} presets={presets} hardware={hardware} />
      )}

      {op === "compress" && (
        <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
          <Field label="Target size (MB)">
            <input
              type="number"
              min={0.1}
              step="any"
              inputMode="decimal"
              value={opts.compress.targetMb}
              onChange={(e) => set("compress", { targetMb: e.target.value })}
              onKeyDown={(e) => e.key === "Enter" && e.preventDefault()}
              className={inputCls}
            />
          </Field>
          <Field label="Codec">
            <Select
              value={opts.compress.preset}
              onChange={(v) => set("compress", { preset: v })}
              options={[
                { value: "mp4-h264", label: "H.264 (MP4)" },
                { value: "mp4-hevc", label: "HEVC (MP4)" },
              ]}
            />
          </Field>
          <Field label="Audio">
            <Select value={opts.compress.audioKbps} onChange={(v) => set("compress", { audioKbps: v })} options={KBPS("Auto")} />
          </Field>
          <div className="flex items-end pb-1.5">
            <Check checked={opts.compress.twoPass} onChange={(v) => set("compress", { twoPass: v })}>
              Two-pass
            </Check>
          </div>
        </div>
      )}

      {op === "trim" && (
        <Field
          label="Mode"
          hint={
            opts.trim.mode === "fast"
              ? "No re-encode. Cuts land on the nearest keyframes."
              : "Re-encodes at high quality. Frame-accurate."
          }
        >
          <Select
            value={opts.trim.mode}
            onChange={(v) => set("trim", { mode: v })}
            options={[
              { value: "fast", label: "Fast (copy)" },
              { value: "precise", label: "Precise (re-encode)" },
            ]}
          />
        </Field>
      )}

      {op === "audio" && (
        <div className="grid grid-cols-2 gap-3">
          <Field label="Format">
            <Select
              value={opts.audio.format}
              onChange={(v) => set("audio", { format: v })}
              options={[
                { value: "copy", label: "Original stream (no re-encode)" },
                ...audioPresets.map((p) => ({ value: p.id, label: p.label })),
              ]}
            />
          </Field>
          {opts.audio.format !== "copy" && !LOSSLESS_AUDIO.has(opts.audio.format) && (
            <Field label="Bitrate">
              <Select value={opts.audio.bitrate} onChange={(v) => set("audio", { bitrate: v })} options={KBPS("Default")} />
            </Field>
          )}
        </div>
      )}

      {op === "gif" && (
        <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
          <Field label="Format">
            <Select
              value={opts.gif.format}
              onChange={(v) => set("gif", { format: v })}
              options={[
                { value: "gif", label: "GIF" },
                { value: "webp", label: "Animated WebP" },
                { value: "mp4", label: "MP4 (loop)" },
              ]}
            />
          </Field>
          <Field label="Frame rate">
            <Select
              value={opts.gif.fps}
              onChange={(v) => set("gif", { fps: v })}
              options={["10", "12", "15", "20", "24", "30"].map((f) => ({ value: f, label: `${f} fps` }))}
            />
          </Field>
          <Field label="Width (px)">
            <input
              type="number"
              min={16}
              max={3840}
              step={1}
              value={opts.gif.width}
              onChange={(e) => set("gif", { width: e.target.value })}
              onKeyDown={(e) => e.key === "Enter" && e.preventDefault()}
              className={inputCls}
            />
          </Field>
          {opts.gif.format === "gif" ? (
            <Field label="Palette">
              <Select
                value={opts.gif.quality}
                onChange={(v) => set("gif", { quality: v })}
                options={[
                  { value: "high", label: "High quality" },
                  { value: "small", label: "Smaller file" },
                ]}
              />
            </Field>
          ) : (
            <span />
          )}
          {opts.gif.format !== "mp4" && (
            <Check checked={opts.gif.loop} onChange={(v) => set("gif", { loop: v })}>
              Loop
            </Check>
          )}
        </div>
      )}
    </div>
  );
}

function ConvertOptions({
  opts,
  set,
  groups,
  presets,
  hardware,
}: {
  opts: OptState;
  set: <K extends keyof OptState>(key: K, patch: Partial<OptState[K]>) => void;
  groups: { g: string; items: Preset[] }[];
  presets: Preset[];
  hardware: boolean;
}) {
  const c = opts.convert;
  const p = presetById(presets, c.preset);
  return (
    <div className="space-y-3">
      <Field label="Preset" hint={p?.description}>
        <select value={c.preset} onChange={(e) => set("convert", { preset: e.target.value })} className={inputCls}>
          {!p && <option value={c.preset}>{presets.length ? "Choose…" : "Loading presets…"}</option>}
          {groups.map(
            ({ g, items }) =>
              items.length > 0 && (
                <optgroup key={g} label={g}>
                  {items.map((x) => (
                    <option key={x.id} value={x.id}>
                      {x.label}
                    </option>
                  ))}
                </optgroup>
              ),
          )}
        </select>
      </Field>

      {p?.group === "Video" && (
        <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
          {p.hardware && (
            <Field label="Encoder">
              <Select
                value={hardware ? c.encoder : "software"}
                disabled={!hardware}
                onChange={(v) => set("convert", { encoder: v })}
                options={[
                  { value: "hardware", label: "Hardware (fast)" },
                  { value: "software", label: "Software (smaller)" },
                ]}
              />
            </Field>
          )}
          <Field label={`Quality: ${c.quality}`}>
            <input
              type="range"
              min={0}
              max={100}
              step={1}
              value={c.quality}
              onChange={(e) => set("convert", { quality: Number(e.target.value) })}
              className="mt-2 accent-blue-600"
            />
          </Field>
          <Field label="Max height">
            <Select value={c.height} onChange={(v) => set("convert", { height: v })} options={HEIGHTS} />
          </Field>
          <Field label="Frame rate">
            <Select value={c.fps} onChange={(v) => set("convert", { fps: v })} options={FPS} />
          </Field>
          <div className="flex items-end pb-1.5">
            <Check checked={c.keepAudio} onChange={(v) => set("convert", { keepAudio: v })}>
              Keep audio
            </Check>
          </div>
          {c.keepAudio && (
            <Field label="Audio bitrate">
              <Select value={c.audioBitrate} onChange={(v) => set("convert", { audioBitrate: v })} options={KBPS("Default")} />
            </Field>
          )}
        </div>
      )}

      {p?.group === "Audio" && (
        <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
          {!LOSSLESS_AUDIO.has(p.id) && (
            <Field label="Bitrate">
              <Select value={c.bitrate} onChange={(v) => set("convert", { bitrate: v })} options={KBPS(p.id === "mp3" ? "VBR (V0)" : "Default")} />
            </Field>
          )}
          <Field label="Sample rate">
            <Select value={c.sampleRate} onChange={(v) => set("convert", { sampleRate: v })} options={RATES} />
          </Field>
        </div>
      )}
    </div>
  );
}
