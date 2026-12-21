import type { FileInfo, Op, Preset } from "../../lib/converter";
import { Check, Field, More, Radios, Select } from "./ui";

export const OPS: { value: Op; label: string }[] = [
  { value: "convert", label: "Convert to another format" },
  { value: "compress", label: "Compress to a file size" },
  { value: "trim", label: "Trim" },
  { value: "audio", label: "Extract the audio" },
  { value: "gif", label: "Make a GIF" },
];

/** The Start button's words for an op and a file count. */
export function actionLabel(op: Op, n: number): string {
  if (n === 0) return { convert: "Convert", compress: "Compress", trim: "Trim", audio: "Extract audio", gif: "Make a GIF" }[op];
  const files = n === 1 ? "1 file" : `${n} files`;
  switch (op) {
    case "convert":
      return `Convert ${files}`;
    case "compress":
      return `Compress ${files}`;
    case "trim":
      return `Trim ${files}`;
    case "audio":
      return `Extract audio from ${files}`;
    case "gif":
      return n === 1 ? "Make 1 GIF" : `Make ${n} GIFs`;
  }
}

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
  encoderName: string | null;
}

type Setter = <K extends keyof OptState>(key: K, patch: Partial<OptState[K]>) => void;

const label = <T extends string>(list: { value: T; label: string }[], v: T) => list.find((o) => o.value === v)?.label ?? v;

function NumberInput({ value, onChange, min, max, step, label: aria }: { value: string; onChange: (v: string) => void; min: number; max?: number; step: number | "any"; label?: string }) {
  return (
    <input
      type="number"
      min={min}
      max={max}
      step={step}
      inputMode="decimal"
      aria-label={aria}
      value={value}
      onChange={(e) => onChange(e.target.value)}
      onKeyDown={(e) => e.key === "Enter" && e.preventDefault()}
      className="ctl w-full tabular-nums"
    />
  );
}

export default function OpOptions({ op, setOp, opts, setOpts, presets, hardware, encoderName }: Props) {
  const set: Setter = (key, patch) => setOpts((s) => ({ ...s, [key]: { ...s[key], ...patch } }));
  const audioPresets = presets.filter((p) => p.group === "Audio");

  return (
    <div className="flex flex-col gap-3">
      <Field label="Action">
        <Select value={op} onChange={setOp} options={OPS} />
      </Field>

      {op === "convert" && <ConvertOptions opts={opts} set={set} presets={presets} hardware={hardware} encoderName={encoderName} />}

      {op === "compress" && (
        <>
          <div className="grid grid-cols-2 gap-3">
            <Field label="Target size (MB)">
              <NumberInput value={opts.compress.targetMb} min={0.1} step="any" onChange={(v) => set("compress", { targetMb: v })} />
            </Field>
            <Field label="Codec">
              <Select
                value={opts.compress.preset}
                onChange={(v) => set("compress", { preset: v })}
                options={[
                  { value: "mp4-h264", label: "H.264" },
                  { value: "mp4-hevc", label: "HEVC" },
                ]}
              />
            </Field>
          </div>
          <More
            title="More"
            summary={[
              opts.compress.audioKbps ? `audio ${opts.compress.audioKbps} kbps` : "audio auto",
              opts.compress.twoPass ? "two-pass" : "one pass",
            ].join(", ")}
          >
            <Field label="Audio bitrate">
              <Select value={opts.compress.audioKbps} onChange={(v) => set("compress", { audioKbps: v })} options={KBPS("Auto")} />
            </Field>
            <Check checked={opts.compress.twoPass} onChange={(v) => set("compress", { twoPass: v })}>
              Two-pass (slower, lands closer to the size)
            </Check>
          </More>
        </>
      )}

      {op === "trim" && (
        <>
          <Radios
            label="Cut"
            value={opts.trim.mode}
            onChange={(v) => set("trim", { mode: v })}
            options={[
              { value: "fast", label: "Fast", hint: "No re-encode. Cuts land on the nearest keyframe." },
              { value: "precise", label: "Precise", hint: "Re-encodes at high quality. Frame-accurate." },
            ]}
          />
          <p className="text-s text-ink-3">Set the start and end of each file under its preview.</p>
        </>
      )}

      {op === "audio" && (
        <div className="grid grid-cols-2 gap-3">
          <Field label="Format">
            <Select
              value={opts.audio.format}
              onChange={(v) => set("audio", { format: v })}
              options={[{ value: "copy", label: "Keep original" }, ...audioPresets.map((p) => ({ value: p.id, label: p.label }))]}
            />
          </Field>
          {opts.audio.format !== "copy" && !LOSSLESS_AUDIO.has(opts.audio.format) && (
            <Field label="Bitrate">
              <Select value={opts.audio.bitrate} onChange={(v) => set("audio", { bitrate: v })} options={KBPS("Default")} />
            </Field>
          )}
        </div>
      )}

      {op === "gif" && <GifOptions opts={opts} set={set} />}
    </div>
  );
}

const GIF_FORMATS = [
  { value: "gif" as const, label: "GIF" },
  { value: "webp" as const, label: "Animated WebP" },
  { value: "mp4" as const, label: "MP4 (loops)" },
];
const GIF_FPS = ["10", "12", "15", "20", "24", "30"].map((f) => ({ value: f, label: `${f} fps` }));

function GifOptions({ opts, set }: { opts: OptState; set: Setter }) {
  const g = opts.gif;
  return (
    <>
      <div className="grid grid-cols-2 gap-3">
        <Field label="Format">
          <Select value={g.format} onChange={(v) => set("gif", { format: v })} options={GIF_FORMATS} />
        </Field>
        <Field label="Width (px)">
          <NumberInput value={g.width} min={16} max={3840} step={1} onChange={(v) => set("gif", { width: v })} />
        </Field>
      </div>
      <More
        title="More"
        summary={[
          `${g.fps} fps`,
          g.format === "gif" ? (g.quality === "high" ? "high quality" : "smaller file") : "",
          g.format !== "mp4" ? (g.loop ? "loops" : "plays once") : "",
        ]
          .filter(Boolean)
          .join(", ")}
      >
        <Field label="Frame rate">
          <Select value={g.fps} onChange={(v) => set("gif", { fps: v })} options={GIF_FPS} />
        </Field>
        {g.format === "gif" && (
          <Field label="Colours">
            <Select
              value={g.quality}
              onChange={(v) => set("gif", { quality: v })}
              options={[
                { value: "high", label: "High quality" },
                { value: "small", label: "Smaller file" },
              ]}
            />
          </Field>
        )}
        {g.format !== "mp4" && (
          <Check checked={g.loop} onChange={(v) => set("gif", { loop: v })}>
            Loop forever
          </Check>
        )}
      </More>
      <p className="text-s text-ink-3">GIFs can be up to 60 seconds. Set a start and end under the preview.</p>
    </>
  );
}

function ConvertOptions({
  opts,
  set,
  presets,
  hardware,
  encoderName,
}: {
  opts: OptState;
  set: Setter;
  presets: Preset[];
  hardware: boolean;
  encoderName: string | null;
}) {
  const c = opts.convert;
  const p = presetById(presets, c.preset);
  const groups = (["Video", "Audio", "Remux"] as const).map((g) => ({ g, items: presets.filter((x) => x.group === g) }));
  const useHw = hardware && c.encoder === "hardware";

  return (
    <>
      <Field label="Format" hint={p?.description}>
        <select value={c.preset} onChange={(e) => set("convert", { preset: e.target.value })} className="ctl w-full">
          {!p && <option value={c.preset}>{presets.length ? "Choose…" : "Loading…"}</option>}
          {groups.map(
            ({ g, items }) =>
              items.length > 0 && (
                <optgroup key={g} label={g === "Remux" ? "Change container only" : g}>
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
        <>
          <Field label="Quality">
            <span className="flex items-center gap-2">
              <input
                type="range"
                min={0}
                max={100}
                step={1}
                value={c.quality}
                aria-label="Quality"
                onChange={(e) => set("convert", { quality: Number(e.target.value) })}
                className="min-w-0 flex-1"
              />
              <span className="w-num text-right text-ink-2 tabular-nums">{c.quality}</span>
            </span>
          </Field>
          <More
            title="More"
            summary={[
              p.hardware ? (useHw ? "hardware" : "software") : "",
              c.height ? `${c.height}p max` : "original size",
              c.fps ? `${c.fps} fps` : "",
              c.keepAudio ? "with audio" : "no audio",
            ]
              .filter(Boolean)
              .join(", ")}
          >
            {p.hardware && (
              <Field
                label="Encoder"
                hint={hardware ? (useHw ? `Uses ${encoderName ?? "the graphics chip"}: much faster.` : "Slower, slightly smaller files.") : "No hardware encoder on this computer."}
              >
                <Select
                  value={hardware ? c.encoder : "software"}
                  disabled={!hardware}
                  onChange={(v) => set("convert", { encoder: v })}
                  options={[
                    { value: "hardware", label: "Hardware (fast)" },
                    { value: "software", label: "Software" },
                  ]}
                />
              </Field>
            )}
            <div className="grid grid-cols-2 gap-3">
              <Field label="Max height">
                <Select value={c.height} onChange={(v) => set("convert", { height: v })} options={HEIGHTS} />
              </Field>
              <Field label="Frame rate">
                <Select value={c.fps} onChange={(v) => set("convert", { fps: v })} options={FPS} />
              </Field>
            </div>
            <Check checked={c.keepAudio} onChange={(v) => set("convert", { keepAudio: v })}>
              Keep audio
            </Check>
            {c.keepAudio && (
              <Field label="Audio bitrate">
                <Select value={c.audioBitrate} onChange={(v) => set("convert", { audioBitrate: v })} options={KBPS("Default")} />
              </Field>
            )}
          </More>
        </>
      )}

      {p?.group === "Audio" && (
        <>
          {!LOSSLESS_AUDIO.has(p.id) && (
            <Field label="Bitrate">
              <Select value={c.bitrate} onChange={(v) => set("convert", { bitrate: v })} options={KBPS(p.id === "mp3" ? "Variable (best)" : "Default")} />
            </Field>
          )}
          <More title="More" summary={c.sampleRate ? label(RATES, c.sampleRate) : "original sample rate"}>
            <Field label="Sample rate">
              <Select value={c.sampleRate} onChange={(v) => set("convert", { sampleRate: v })} options={RATES} />
            </Field>
          </More>
        </>
      )}
    </>
  );
}
