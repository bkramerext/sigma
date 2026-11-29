import { isValidElement, type ReactNode } from 'react';
import ReactMarkdown from 'react-markdown';
import remarkGfm from 'remark-gfm';
import remarkMath from 'remark-math';
import rehypeKatex from 'rehype-katex';
import { escapeUnmatchedInlineDollars } from './markdown-dollars';
import { sizeFractionParentheses } from './math-parentheses';
import { collapsibleMarkdownSections } from './markdown-sections';
import 'katex/dist/katex.min.css';

type MarkdownNode = {
  type: string;
  value?: string;
  children?: MarkdownNode[];
  url?: string;
  data?: Record<string, unknown>;
};

const unicodeMathCommands: Record<string, string> = {
  α: '\\alpha', β: '\\beta', γ: '\\gamma', δ: '\\delta', ε: '\\epsilon', ζ: '\\zeta',
  η: '\\eta', θ: '\\theta', ι: '\\iota', κ: '\\kappa', λ: '\\lambda', μ: '\\mu',
  ν: '\\nu', ξ: '\\xi', π: '\\pi', ρ: '\\rho', σ: '\\sigma', τ: '\\tau',
  φ: '\\phi', χ: '\\chi', ψ: '\\psi', ω: '\\omega',
  Α: 'A', Β: 'B', Γ: '\\Gamma', Δ: '\\Delta', Θ: '\\Theta', Λ: '\\Lambda',
  Ξ: '\\Xi', Π: '\\Pi', Σ: '\\Sigma', Φ: '\\Phi', Ψ: '\\Psi', Ω: '\\Omega',
  '−': '-', '≠': '\\ne', '≤': '\\le', '≥': '\\ge', '≈': '\\approx',
  '∞': '\\infty', '∫': '\\int', '∑': '\\sum', '√': '\\sqrt',
  '±': '\\pm', '×': '\\times', '÷': '\\div',
};

function isTechnicalIdentifier(value: string): boolean {
  return /^[A-Z][A-Z\d]*(?:_[A-Z\d]+)+$/.test(value)
    || /(?:^|\b)(?:[A-Z][A-Z\d]*_){2,}[A-Z\d]+\b/.test(value);
}

function mathSource(value: string): string {
  return value
    .replace(/√\s*\(([^()]+)\)/g, '\\sqrt{$1}')
    .replace(/√([\p{L}\d]+)/gu, '\\sqrt{$1}')
    .replace(/[α-ωΑ-Ω−≠≤≥≈∞∫∑√±×÷]/gu, (symbol, index, original) => {
      const command = unicodeMathCommands[symbol] ?? symbol;
      // Without a token boundary, "≤exp" becomes the invalid TeX command "\\leexp".
      return /^\\[a-zA-Z]+$/u.test(command) && /[A-Za-z]/u.test(original[index + symbol.length] ?? '')
        ? `${command} `
        : command;
    })
    .replace(/²/g, '^{2}').replace(/³/g, '^{3}')
    // A single variable multiplied by a parenthesized expression is the
    // WHOLE numerator: n(n+1)/2 must not render as n(n + 1/2).
    .replace(/(?<![A-Za-z\\])([A-Za-z])\s*\(([^()\n]{1,50})\)\s*\/\s*(\d+)\b/gu,
      (_match, variable: string, inner: string, divisor: string) => `\\frac{${variable}(${inner})}{${divisor}}`)
    .replace(/\(([^()]*(?:\([^()]*\)[^()]*)*)\)\s*\/\s*\(([^()]*(?:\([^()]*\)[^()]*)*)\)/gu, '\\frac{$1}{$2}')
    .replace(/\(([^()]+)\)\s*\/\s*\(([^()]+)\)/gu, '\\frac{$1}{$2}')
    .replace(/_\(([^()]+)\)/gu, '_{$1}')
    .replace(/([\p{L}\d)]+)\s*\/\s*\[([^\[\]\n]+)\]/gu, '\\frac{$1}{$2}')
    .replace(/([\p{L}\d)]+)\s*\/\s*\(([^()\n]+)\)/gu, '\\frac{$1}{$2}')
    .replace(/([\p{L}\d)]+)\s*\/\s*([\p{L}\d(][^\s,;.!?)]*)/gu, (match, numerator: string, denominator: string, offset: number, original: string) => {
      // Never turn h/n_h into a fraction inside the subscript of w_h/n_h.
      if (/[_^\\]/u.test(original[offset - 1] ?? '')) return match;
      const cleanDenominator = denominator.replace(/[.,;:!?]+$/u, '');
      return `\\frac{${numerator}}{${cleanDenominator}}`;
    })
    .replace(/_([a-zA-Z][a-zA-Z0-9]*|\d+)/gu, '_{$1}');
}

type Candidate = { start: number; end: number; value: string; priority: number };

function candidates(text: string, structuralContext = ''): Candidate[] {
  const found: Candidate[] = [];
  const add = (regex: RegExp, priority: number, acceptable: (match: RegExpExecArray) => boolean) => {
    let match: RegExpExecArray | null;
    while ((match = regex.exec(text))) {
      if (acceptable(match)) found.push({ start: match.index, end: match.index + match[0].length, value: match[0], priority });
      if (!match[0].length) regex.lastIndex++;
    }
  };

  // A raw TeX expression with well-balanced braces is one mathematical span.
  // Extracting a smaller equation fragment can otherwise split a \Sigma term
  // and leave half of a research identity unrendered.
  add(/(?<![\p{L}\p{N}_])[\p{L}\p{N}{}^_+=*/().−-]*(?:\\(?:Sigma|sum|prod|frac|sqrt|mathbb|operatorname|geq|ge|leq|le|cdot|infty)(?![A-Za-z])[\p{L}\p{N}{}^_+=*/().\\−-]*)+/gu, 11, match => {
    let depth = 0;
    for (const symbol of match[0]) {
      if (symbol === '{') depth++;
      if (symbol === '}' && --depth < 0) return false;
    }
    return depth === 0;
  });

  // Recognize the complete figurate-number formula rather than extracting
  // only (n+1)/2 and leaving the outside n as ordinary text.
  add(/(?<![\p{L}\p{N}_])(?:\d+\s*[+−-]\s*)?[A-Za-z]\s*\(\s*[A-Za-z]\s*[+−-]\s*\d+\s*\)\s*\/\s*\d+\b/gu, 9, () => true);

  // Fractions are recognized only when their shape or surrounding words indicate
  // a quotient. This keeps dates, paths, URLs and version strings as prose.
  add(/\([^()\n]{1,60}\)\s*\/\s*\([^()\n]{1,60}\)|\([^()\n]{1,60}\)\s*\/\s*(?:\d+|[a-zA-Zα-ωΑ-Ω])|(?:\d+|[a-zA-Zα-ωΑ-Ω])\s*\/\s*\([^()\n]{1,60}\)/gu, 4, () => true);
  add(/\b\d{1,3}\s*\/\s*\d{1,3}\b/gu, 3, match => {
    const before = text.slice(Math.max(0, match.index - 65), match.index).toLowerCase();
    const after = text.slice(match.index + match[0].length, match.index + match[0].length + 28).toLowerCase();
    if (/(?:https?:|file:|\b(?:v|version)\s*)$/u.test(before) || /^(?:\/|\d|\.\d)/u.test(after)) return false;
    if (/\b(?:probability|fraction|ratio|chance|likelihood|one half|half|quotient|divided by|over)\s+(?:is|of|equals|was|:)?\s*$/u.test(before)) return true;
    if (/\b(?:probability|fraction|ratio|likelihood)\b/u.test(structuralContext.toLowerCase())) return true;
    return false;
  });
  add(/\([a-zA-Zα-ωΑ-Ω\d+−*^²³\s]{1,50}\)\s*\/\s*\([a-zA-Zα-ωΑ-Ω\d+−*^²³\s]{1,50}\)/gu, 5, () => true);

  // Unicode inequalities are unambiguous math cues. Keep the candidate tight
  // around the relation so surrounding research prose remains outside math.
  add(/[\p{L}\p{N}α-ωΑ-Ω{}()[\]|+−\-*/^_∫∞]+(?:\s*[+−*/±]\s*[\p{L}\p{N}α-ωΑ-Ω{}()[\]|+−\-*/^_∫∞]+)*\s*(?:≠|≤|≥|≈)\s*[\p{L}\p{N}α-ωΑ-Ω{}()[\]|+−\-*/^_∫∞]+(?:\s*[+−*/±]\s*[\p{L}\p{N}α-ωΑ-Ω{}()[\]|+−\-*/^_∫∞]+)*/gu, 7, () => true);

  // A local equation is a mathematical span even when ordinary prose follows it.
  add(/(?<![\p{L}\p{N}_])(?:[a-zα-ωΑ-Ω]|[A-Z])(?:_[a-zA-Zα-ωΑ-Ω\d{}+-]+)?(?:\([^()\s]{1,24}\))?\s*(?:=|≠|≤|≥|≈|<|>)\s*[\p{L}\p{N}²³√±−+*/^_{}()\[\]|∞∫\-]+(?:\s*(?:=|≠|≤|≥|≈|<|>|[+−*/±])\s*[\p{L}\p{N}²³√±−+*/^_{}()\[\]|∞∫\-]+)*/gu, 6, match => {
    const expression = match[0].trim().replace(/[.,;:!?]+$/u, '');
    const relation = expression.match(/(?:=|≠|≤|≥|≈|<|>)/u);
    if (!relation || relation.index === undefined) return false;
    const right = expression.slice(relation.index + relation[0].length).trim();
    if (!/[\p{L}\d]/u.test(right)) return false;
    const boundary = Math.max(text.lastIndexOf('.', match.index), text.lastIndexOf('!', match.index), text.lastIndexOf('?', match.index), text.lastIndexOf(';', match.index), 0);
    const precedingSentence = text.slice(Math.max(boundary, match.index - 100), match.index).toLowerCase();
    const hasMathematicalCue = /\b(?:equation|root|roots|sequence|term|variable|function|probability|fraction|ratio|solution|solve|formula|identity|satisf(?:y|ies)|denote|defined|obtain|substitute|calculate|compute|evaluate|algebraic|mathematical|meromorphic|continuation|half-plane)\b/u.test(precedingSentence);
    const hasFormulaStructure = /[+−\-*/^_{}²³√±×÷<>≤≥≠≈∑∫]/u.test(right);
    if (!hasFormulaStructure && !hasMathematicalCue) return false;
    // Trim a natural-language continuation after a mathematical expression.
    const trimmed = expression.replace(/\s+(?:(?:relates|where|which|that|and|or|for|with|from|to|is|are|was|were|because|since|as|if|then)\b|[A-Z][a-z]+(?:['’]s)?\s+equation\b)[\s\S]*$/u, '').trim();
    if (trimmed.length < 3) return false;
    match[0] = trimmed;
    return true;
  });

  // Only single-letter, lower-case bases are plausible bare subscripts. The
  // surrounding semantic cue prevents identifiers such as file_state from
  // being reinterpreted merely because they contain an underscore.
  add(/\b[a-zα-ω]_(?:\{[a-zA-Zα-ωΑ-Ω\d,+-]+\}|\([a-zA-Zα-ωΑ-Ω\d,+-]+\)|[a-zA-Zα-ωΑ-Ω\d]+)\b/gu, 2, match => {
    const boundary = Math.max(text.lastIndexOf('.', match.index), text.lastIndexOf('!', match.index), text.lastIndexOf('?', match.index), text.lastIndexOf(';', match.index), 0);
    const before = text.slice(Math.max(boundary, match.index - 90), match.index).toLowerCase();
    const afterBoundary = [text.indexOf('.', match.index), text.indexOf('!', match.index), text.indexOf('?', match.index), text.indexOf(';', match.index)].filter(index => index >= 0);
    const afterEnd = Math.min(...(afterBoundary.length ? afterBoundary : [text.length]), match.index + match[0].length + 80);
    const after = text.slice(match.index + match[0].length, afterEnd).toLowerCase();
    if (isTechnicalIdentifier(match[0])) return false;
    return /\b(?:variable|sequence|term|value|index|coefficient|subscript|denote|let|define|where|of)\b/u.test(before)
      || /^\s*(?:=|\b(?:is|denotes|satisfies|equals|represents)\b)/u.test(after)
      || /[=+−*]/u.test(before.slice(-18));
  });

  // Select non-overlapping spans, preferring equation/context and structured
  // fractions over shorter matches.
  found.sort((a, b) => b.priority - a.priority || a.start - b.start || b.end - a.end);
  const selected: Candidate[] = [];
  for (const candidate of found) {
    if (selected.some(item => candidate.start < item.end && item.start < candidate.end)) continue;
    selected.push(candidate);
  }
  return selected.sort((a, b) => a.start - b.start);
}

function inlineMath(value: string): MarkdownNode {
  // Existing TeX commands are already a representation, not a hint for the
  // loose fraction/subscript normalizer. Leave their exact tokens alone.
  const source = /\\[a-zA-Z]+/.test(value) ? value : mathSource(value);
  return {
    type: 'inlineMath',
    value: source,
    data: {
      hName: 'code',
      hProperties: { className: ['language-math', 'math-inline'] },
      hChildren: [{ type: 'text', value: source }],
    },
  };
}

function semanticMath(): (tree: MarkdownNode) => void {
  return tree => {
    const getText = (node: MarkdownNode): string => `${node.value ?? ''}${(node.children ?? []).map(getText).join(' ')}`;
    const visit = (node: MarkdownNode, parent?: MarkdownNode, ancestors: MarkdownNode[] = []) => {
      if (node.type === 'text' && typeof node.value === 'string' && parent) {
        const tableContext = ancestors.filter(item => item.type === 'table').map(getText).join(' ');
        const matches = candidates(node.value, tableContext);
        if (!matches.length) return;
        const replacement: MarkdownNode[] = [];
        let offset = 0;
        for (const match of matches) {
          if (match.start > offset) replacement.push({ type: 'text', value: node.value.slice(offset, match.start) });
          replacement.push(inlineMath(match.value));
          offset = match.end;
        }
        if (offset < node.value.length) replacement.push({ type: 'text', value: node.value.slice(offset) });
        const index = parent.children?.indexOf(node) ?? -1;
        if (index >= 0) parent.children?.splice(index, 1, ...replacement);
        return;
      }
      if (node.type === 'link' || node.type === 'linkReference' || node.type === 'image' || node.type === 'imageReference') return;
      for (const child of [...(node.children ?? [])]) visit(child, node, [...ancestors, node]);
    };
    visit(tree);
  };
}

/** KaTeX defaults to fixed-size parentheses, even around stacked fractions.
 * Modify only the render tree's math nodes; keep source text unchanged. */
function sizedMathParentheses(): (tree: MarkdownNode) => void {
  return tree => {
    const visit = (node: MarkdownNode): void => {
      if ((node.type === 'inlineMath' || node.type === 'math') && typeof node.value === 'string') {
        node.value = sizeFractionParentheses(node.value);
        return;
      }
      for (const child of node.children ?? []) visit(child);
    };
    visit(tree);
  };
}

/** Normalize legacy TeX delimiters and safely close block math at paragraph boundaries. */
export function markdownWithMathDelimiters(body: string): string {
  const code = /(^|\n)([ \t]*)(`{3,}|~{3,})[^\n]*\n[\s\S]*?\n[ \t]*\3[^\n]*(?=\n|$)|(`+)[^`\n]*\4/g;
  const replaceOutsideCode = (source: string, pattern: RegExp, replacement: (match: RegExpExecArray) => string) => {
    const protectedRanges: Array<[number, number]> = [];
    let match: RegExpExecArray | null;
    while ((match = code.exec(source))) protectedRanges.push([match.index, match.index + match[0].length]);
    code.lastIndex = 0;
    const isProtected = (index: number) => protectedRanges.some(([start, end]) => index >= start && index < end);
    let result = '';
    let cursor = 0;
    while ((match = pattern.exec(source))) {
      if (isProtected(match.index)) continue;
      let slashCount = 0;
      for (let index = match.index - 1; index >= 0 && source[index] === '\\'; index--) slashCount++;
      if (slashCount % 2) continue;
      result += source.slice(cursor, match.index) + replacement(match);
      cursor = match.index + match[0].length;
    }
    pattern.lastIndex = 0;
    return cursor ? result + source.slice(cursor) : source;
  };
  let normalized = replaceOutsideCode(body, /(?<!\\)\\\[([\s\S]*?)(?<!\\)\\\]/g, item => `$$\n${item[1]}\n$$`);
  // Legacy research notes sometimes have an unclosed display opener at the
  // start of a paragraph. Its paragraph boundary provides a safe local close.
  normalized = replaceOutsideCode(normalized, /(^|\n)([ \t]*)\\\[[ \t]*\n([\s\S]*?)(?=\n[ \t]*\n|\n[ \t]*\\\[|$)/g,
    match => `${match[1]}${match[2]}$$\n${match[3].trim()}\n$$`);
  // Apply the inline legacy form only to complete, unescaped pairs.
  normalized = replaceOutsideCode(normalized, /(?<!\\)\\\(([^\n]*?)(?<!\\)\\\)/g, item => `$${item[1]}$`);

  // An unmatched dollar is prose (often currency). Escape it for the math parser
  // while preserving the displayed character and leave matched delimiters intact.
  const lines = normalized.split('\n');
  let inFence = false;
  let fenceCharacter = '';
  let match: RegExpExecArray | null;
  return lines.map(line => {
    const fenceMatch = line.match(/^\s*(`{3,}|~{3,})/u);
    if (fenceMatch) {
      if (!inFence) { inFence = true; fenceCharacter = fenceMatch[1][0]; }
      else if (fenceMatch[1][0] === fenceCharacter) inFence = false;
      return line;
    }
    if (inFence) return line;
    const codeSpan = /(`+)[^`\n]*?\1/gu;
    let result = '';
    let cursor = 0;
    while ((match = codeSpan.exec(line))) {
      result += escapeUnmatchedInlineDollars(line.slice(cursor, match.index)) + match[0];
      cursor = match.index + match[0].length;
    }
    return result + escapeUnmatchedInlineDollars(line.slice(cursor));
  }).join('\n');
}

export default function RenderedMarkdown({ body, citationProjectPath, citationUrls = [], questionHeadingAction, collapsibleCodeBlocks = false, collapsibleSections = false }: { body: string; citationProjectPath?: string; citationUrls?: string[]; questionHeadingAction?: ReactNode; collapsibleCodeBlocks?: boolean; collapsibleSections?: boolean }) {
  const allowedCitationUrls = new Set(citationUrls);
  const urlTransform = (url: string) => {
    if (url.startsWith('#')) return url;
    if (!citationProjectPath || !url.startsWith('/project?')) return '';
    try {
      const parsed = new URL(url, window.location.origin);
      const params = parsed.searchParams;
      const targets = ['reveal_session', 'reveal_artifact', 'reveal_understanding', 'reveal_project', 'reveal_strategy'];
      const selected = targets.filter(key => params.has(key));
      const validTarget = selected.length === 1
        || (selected.length === 2 && selected.includes('reveal_session') && selected.includes('reveal_artifact'));
      // Outcome focus is an optional modifier, not another navigation target.
      // It is valid only on a single session-level citation, never on an
      // artifact or other destination. Exact server-issued URL matching
      // below remains mandatory.
      const allowed = new Set(['path', ...targets, 'reveal_outcome']);
      const validOutcome = !params.has('reveal_outcome')
        || (params.get('reveal_outcome') === '1' && selected.length === 1 && selected[0] === 'reveal_session');
      let hasUnexpectedParameter = false;
      const counts = new Map<string, number>();
      params.forEach((_value, key) => {
        if (!allowed.has(key)) hasUnexpectedParameter = true;
        counts.set(key, (counts.get(key) ?? 0) + 1);
      });
      const identifier = /^[0-9a-f]{8}-[0-9a-f]{4}-[1-8][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i;
      const validId = (key: string) => identifier.test(params.get(key) ?? '');
      const validTargetValues = selected.length === 2
        ? validId('reveal_session') && validId('reveal_artifact')
        : selected[0] === 'reveal_session' ? validId('reveal_session')
          : selected[0] === 'reveal_strategy' ? validId('reveal_strategy')
            : params.get(selected[0] ?? '') === '1';
      if (parsed.origin !== window.location.origin || parsed.pathname !== '/project'
        || params.get('path') !== citationProjectPath || !validTarget
        || hasUnexpectedParameter || !validTargetValues || !validOutcome
        || [...counts.values()].some(count => count !== 1)) return '';
      const destination = `${parsed.pathname}${parsed.search}`;
      return allowedCitationUrls.has(destination) ? destination : '';
    } catch { return ''; }
  };
  return <ReactMarkdown skipHtml remarkPlugins={[remarkGfm, remarkMath, semanticMath, sizedMathParentheses]}
    rehypePlugins={[[rehypeKatex, { trust: false, throwOnError: false, errorColor: '#c8d3dc' }], ...(collapsibleSections ? [collapsibleMarkdownSections] : [])]}
    urlTransform={urlTransform}
    components={{
      img: () => null,
      pre: ({ node: _node, children, ...props }) => {
        if (!collapsibleCodeBlocks) return <pre {...props}>{children}</pre>;
        const codeClass = isValidElement<{ className?: string }>(children) ? children.props.className ?? '' : '';
        const language = codeClass.match(/(?:^|\s)language-([a-z0-9_+-]+)/i)?.[1];
        const label = language ? language.toUpperCase() : 'Code';
        return <details className="markdown-collapsible-code">
          <summary><span className="markdown-code-chevron" aria-hidden="true"/><span>{label} code</span></summary>
          <pre {...props}>{children}</pre>
        </details>;
      },
      // Markdown link titles must use SIGMA's tooltip; never emit a native HTML title.
      a: ({ title, ...props }) => <a {...props} data-tooltip={title} />,
      h2: ({ children }) => {
        // Only the explicitly configured ELI5 view gets a heading copy action.
        const title = (Array.isArray(children) ? children.filter(item => typeof item === 'string').join('') : typeof children === 'string' ? children : '').trim().toLowerCase();
        return <h2>{children}{title === 'the question' && questionHeadingAction}</h2>;
      },
    }}>{markdownWithMathDelimiters(body)}</ReactMarkdown>;
}
