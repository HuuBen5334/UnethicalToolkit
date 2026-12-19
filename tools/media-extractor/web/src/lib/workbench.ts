// `window.workbench`: the page bridge the Workbench app (macOS and Windows) injects
// before our scripts run (docs/ARCHITECTURE.md, "Page bridge"). Undefined in a
// plain browser, where the Convert tab falls back to uploads.

export interface WorkbenchBridge {
  version: number;
  openFiles(opts?: { types?: string[]; multiple?: boolean; title?: string }): Promise<string[]>;
  chooseFolder(opts?: { title?: string }): Promise<string | null>;
  reveal(path: string): Promise<void>;
  setDirty?(dirty: boolean): Promise<void>;
  onOpenFiles(cb: (paths: string[]) => void): unknown;
  onDrag(cb: (state: "enter" | "leave") => void): unknown;
}

declare global {
  interface Window {
    workbench?: WorkbenchBridge;
  }
}

export const workbench: WorkbenchBridge | undefined =
  typeof window !== "undefined" ? window.workbench : undefined;
