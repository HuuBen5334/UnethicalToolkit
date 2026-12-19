/// <reference types="vite/client" />

interface ImportMetaEnv {
  /** Converter API base URL. Default: same origin (the local server serves both). */
  readonly VITE_CONVERTER_URL?: string;
}

interface ImportMeta {
  readonly env: ImportMetaEnv;
}
