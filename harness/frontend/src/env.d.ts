declare module "markdown-it-texmath" {
  import type MarkdownIt from "markdown-it";

  export interface TexmathOptions {
    delimiters?: string | string[];
    outerSpace?: boolean;
    engine?: {
      renderToString: (tex: string, options?: Record<string, unknown>) => string;
    };
  }

  const texmath: MarkdownIt.PluginWithOptions<TexmathOptions>;
  export default texmath;
}

interface MathJaxGlobal {
  startup?: {
    promise: Promise<void>;
  };
  typesetPromise?: (elements?: (HTMLElement | Document)[]) => Promise<void>;
  typesetClear?: (elements?: (HTMLElement | Document)[]) => void;
}

interface Window {
  MathJax?: MathJaxGlobal;
}
