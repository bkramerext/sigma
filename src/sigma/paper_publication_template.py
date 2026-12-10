"""Presentation-only, reversible TeX overlay for accepted SIGMA manuscripts."""

import hashlib
import re

from sigma.publication_styles import PublicationStyle

REPORT_TEMPLATE_REVISION = 4
MARKER = "% SIGMA REPORT STYLE"
ACADEMIC_REPAIR_REVISION = 4
_ACADEMIC_PREFIX = "% SIGMA ACADEMIC REPAIR v4\n"
_REPORT_PREFIX_V1 = r"\PassOptionsToPackage{table}{xcolor}% SIGMA REPORT STYLE OPTIONS v1" + "\n"
_REPORT_PREAMBLE_V1 = r"""% SIGMA REPORT STYLE BEGIN v1
\usepackage{fontspec,caption,fancyhdr,etoolbox,colortbl}
\setmainfont[BoldFont={Noto Serif Bold},ItalicFont={Noto Serif Italic},
  BoldItalicFont={Noto Serif Bold Italic}]{Noto Serif Regular}
\setsansfont[BoldFont={Lato Bold},ItalicFont={Lato Italic},
  BoldItalicFont={Lato Bold Italic}]{Lato Regular}
\geometry{letterpaper,left=60bp,right=60bp,top=60bp,bottom=48bp,footskip=18bp}
\definecolor{sigmaText}{HTML}{18242D}
\definecolor{sigmaHeader}{HTML}{244B60}
\definecolor{sigmaRow}{HTML}{F2F5F6}
\definecolor{sigmaRule}{HTML}{C8D3DA}
\definecolor{sigmaFooter}{HTML}{52636E}
\linespread{1}
\makeatletter
\renewcommand\normalsize{\@setfontsize\normalsize{10.5bp}{15.1bp}}
\renewcommand\maketitle{\par\begingroup\raggedright\normalfont
  {\bfseries\fontsize{22bp}{28bp}\selectfont\@title\par}
  \vspace{8bp}{\sffamily\fontsize{10bp}{14bp}\selectfont\@author\par}
  \ifx\@date\@empty\else\@date\par\fi\endgroup\vspace{8bp}}
\makeatother
\titleformat{\section}{\sffamily\bfseries\fontsize{14bp}{18bp}\selectfont
  \color{sigmaHeader}}{\thesection}{0.8em}{}
\titleformat{\subsection}{\sffamily\bfseries\fontsize{11bp}{15bp}\selectfont
  \color{sigmaText}}{\thesubsection}{0.7em}{}
\DeclareCaptionFont{sigmaCaption}{\sffamily\fontsize{9.3bp}{12.8bp}\selectfont\color{sigmaText}}
\captionsetup{font=sigmaCaption,justification=raggedright,singlelinecheck=false}
\fancypagestyle{sigmaReport}{\fancyhf{}
  \fancyfoot[L]{\sffamily\fontsize{8.5bp}{11bp}\selectfont\color{sigmaFooter}SIGMA AI-assisted research synthesis}
  \fancyfoot[R]{\sffamily\fontsize{8.5bp}{11bp}\selectfont\color{sigmaFooter}\thepage}
  \renewcommand{\headrulewidth}{0pt}\renewcommand{\footrulewidth}{0.4bp}
  \renewcommand{\footrule}{\hbox to\headwidth{\color{sigmaRule}\leaders\hrule height\footrulewidth\hfill}}}
\AtBeginDocument{\normalsize\raggedright\color{sigmaText}\setlength{\parskip}{8bp}
  \setlength{\parindent}{0pt}\pagestyle{sigmaReport}}
\newif\ifsigmaTableHeader
\let\sigmaTextBF\textbf
\newcommand{\sigmaTableStyle}{\sffamily\fontsize{9.1bp}{12.2bp}\selectfont\color{sigmaText}
  \setlength{\tabcolsep}{7bp}\rowcolors{2}{sigmaRow}{white}\global\sigmaTableHeaderfalse
  \renewcommand{\textbf}[1]{\sigmaTextBF{\ifsigmaTableHeader\color{white}\fi##1}}}
\AtBeginEnvironment{tabular}{\sigmaTableStyle}
\AtBeginEnvironment{longtable}{\sigmaTableStyle}
% SIGMA REPORT STYLE END v1
"""
_HEADER = r"""\rowcolor{sigmaHeader}% SIGMA REPORT STYLE HEADER v1
\noalign{\global\sigmaTableHeadertrue}% SIGMA REPORT STYLE HEADER v1
"""
_HEADER_END = r"""\noalign{\global\sigmaTableHeaderfalse}% SIGMA REPORT STYLE HEADER END v1
"""


# Revision 1 remains readable, byte-for-byte. Revision 2 uses exact static faces.
_REPORT_PREFIX = _REPORT_PREFIX_V1.replace("v1", "v2")
REPORT_PREAMBLE = (
    _REPORT_PREAMBLE_V1.replace(
        r"\setmainfont[BoldFont={Noto Serif Bold},ItalicFont={Noto Serif Italic},"
        "\n"
        r"  BoldItalicFont={Noto Serif Bold Italic}]{Noto Serif Regular}",
        r"\setmainfont[Path=./,Extension=.ttf,UprightFont=*-Regular,BoldFont=*-Bold,"
        "\n"
        r"  ItalicFont=*-Italic,BoldItalicFont=*-BoldItalic]{NotoSerif}",
    )
    .replace(
        r"\setsansfont[BoldFont={Lato Bold},ItalicFont={Lato Italic},"
        "\n"
        r"  BoldItalicFont={Lato Bold Italic}]{Lato Regular}",
        r"\setsansfont[Path=./,Extension=.ttf,UprightFont=*-Regular,BoldFont=*-Bold,"
        "\n"
        r"  ItalicFont=*-Italic,BoldItalicFont=*-BoldItalic]{Lato}",
    )
    .replace("STYLE BEGIN v1", "STYLE BEGIN v2")
    .replace("STYLE END v1", "STYLE END v2")
)


_REPORT_PREFIX_V3 = _REPORT_PREFIX.replace("v2", "v3")
_REPORT_PREAMBLE_V3 = REPORT_PREAMBLE.replace("STYLE BEGIN v2", "STYLE BEGIN v3").replace(
    "STYLE END v2", "STYLE END v3"
)
_REPORT_PREFIX_V4 = _REPORT_PREFIX.replace("v2", "v4")
_REPORT_PREAMBLE_V4 = REPORT_PREAMBLE.replace("STYLE BEGIN v2", "STYLE BEGIN v4").replace(
    "STYLE END v2", "STYLE END v4"
)
_MATH_REPAIR = re.compile(r"% SIGMA REPORT STYLE MATH v([34]) ([0-9]{1,5}) ([0-9a-f]{2,32000})\n")
_CORRUPTED_LEQ = re.compile(r"(?<=[A-Za-z0-9})\]])\[U\+0004\]leq(?=\s+[A-Za-z0-9({\\])")
_ESCAPED_REPORT_MATH = re.compile(
    r"\\\$[^\r\n]{1,4000}?\\\$"
    r"|\\textbackslash\{\}\([^\r\n]{1,4000}?\\textbackslash\{\}\)"
    r"|\\textbackslash\{\}\[[^\r\n]{1,4000}?\\textbackslash\{\}\]"
)
_LITERAL_LINE = re.compile(
    r"\\(?:texttt|url|path|verb|lstinline|mintinline|section|subsection|caption|title)\b"
    r"|(?<!\\)%"
)
_TEX_STATE_TOKEN = re.compile(r"\\(?:[A-Za-z@]+|.)|%[^\n]*|\$\$?|[{}]")


def _repair_control_leq(escaped: str) -> str:
    """Repair only the observed corrupt relational operator in exact escaped math."""
    from sigma import papers
    from sigma.project_reports import _latex

    if escaped.count("[U+0004]leq") != 1 or escaped.count("[U+") != 1:
        return escaped
    original = escaped
    for encoded, literal in papers._LATEX_ESCAPE_INVERSE:
        original = original.replace(encoded, literal)
    if not (original.startswith("$") and original.endswith("$")):
        return escaped
    encoded = _latex(original)
    if escaped not in (encoded, encoded.replace(r"\_", r"\_\allowbreak{}")):
        return escaped
    body = original[1:-1]
    repaired, count = _CORRUPTED_LEQ.subn(lambda _: r"\leq", body)
    if count != 1 or not papers._safe_math(repaired):
        return escaped
    return "$" + repaired + "$"


def _repair_math_span(escaped: str, *, revision: int = REPORT_TEMPLATE_REVISION) -> str:
    """Recover an exact renderer escape, never arbitrary printable TeX."""
    from sigma import papers
    from sigma.project_reports import _latex

    if revision >= 4 and "[U+" in escaped:
        return _repair_control_leq(escaped)

    # Existing safe restoration already handles explicit paired delimiters and
    # commands. Plain equations were excluded by its backslash requirement.
    if r"\textbackslash{}" in escaped:
        repaired, count = papers._restore_escaped_math_in_tex(escaped)
        return repaired if count == 1 else escaped

    original = escaped
    for encoded, literal in papers._LATEX_ESCAPE_INVERSE:
        original = original.replace(encoded, literal)
    if not (original.startswith("$") and original.endswith("$")):
        return escaped
    body = original[1:-1]
    # Distinguish ordinary currency and prose from equations. Admit only
    # single-letter identifiers, numeric constants and mathematical operators.
    if (
        not papers._PDF_PRINTED_MATH.fullmatch(original)
        or not re.fullmatch(r"[A-Za-z0-9 \t.,+\-*/=^_!(){}\[\]<>|]+", body)
        or re.search(r"[A-Za-z]{2,}", body)
        or not papers._safe_math(body)
    ):
        return escaped
    encoded = _latex(original)
    if escaped not in (encoded, encoded.replace(r"\_", r"\_\allowbreak{}")):
        return escaped
    return original


def _recover_report_math(tex: str, revision: int) -> str:
    """Reversible, deterministic rendering repair; retain literal/code lines."""
    begin = "\\begin{document}\n"
    head, body = tex.split(begin, 1)
    # Do not reinterpret raw verbatim or untracked math environments.
    if re.search(
        r"\\begin\{(?:verbatim\*?|Verbatim|lstlisting|minted|equation\*?|"
        r"align\*?|gather\*?|multline\*?)\}",
        body,
    ):
        return tex

    # Do not reinterpret literal dollars inside existing math or grouped
    # arguments (including a multiline \texttt argument). The accepted
    # renderer emits ordinary inline/display math with these delimiters.
    depth = 0
    math: str | None = None

    def advance(source: str) -> None:
        nonlocal depth, math
        for token_match in _TEX_STATE_TOKEN.finditer(source):
            token = token_match.group()
            if token.startswith("%"):
                continue
            if token == "{":
                depth += 1
            elif token == "}":
                depth -= 1
            elif token in ("$", "$$"):
                math = None if math == token else token
            elif token in (r"\(", r"\["):
                math = r"\)" if token == r"\(" else r"\]"
            elif token == math:
                math = None

    lines: list[str] = []
    for line in body.splitlines(keepends=True):
        if _LITERAL_LINE.search(line):
            advance(line)
            lines.append(line)
            continue
        parts: list[str] = []
        cursor = 0
        for match in _ESCAPED_REPORT_MATH.finditer(line):
            prefix = line[cursor : match.start()]
            advance(prefix)
            parts.append(prefix)
            original = match.group()
            replacement = (
                _repair_math_span(original, revision=revision)
                if depth == 0 and math is None
                else original
            )
            if replacement != original:
                receipt = original.encode("utf-8").hex()
                parts.append(
                    f"% SIGMA REPORT STYLE MATH v{revision} {len(replacement)} {receipt}\n{replacement}"
                )
            else:
                parts.append(original)
            advance(original)
            cursor = match.end()
        remainder = line[cursor:]
        advance(remainder)
        parts.append(remainder)
        lines.append("".join(parts))
    return head + begin + "".join(lines)


def _reverse_report_math(tex: str, revision: int) -> str:
    result: list[str] = []
    cursor = 0
    for match in _MATH_REPAIR.finditer(tex):
        if match.start() < cursor:
            raise ValueError("Overlapping Report math repair receipts")
        result.append(tex[cursor : match.start()])
        if int(match.group(1)) != revision:
            raise ValueError("Unexpected Report math repair revision")
        length = int(match.group(2))
        original = bytes.fromhex(match.group(3)).decode("utf-8")
        end = match.end() + length
        if _repair_math_span(original, revision=revision) != tex[match.end() : end]:
            raise ValueError("Altered Report math repair receipt")
        result.append(original)
        cursor = end
    result.append(tex[cursor:])
    return "".join(result)


def uses_static_fonts(tex: str) -> bool:
    return tex.startswith((_REPORT_PREFIX, _REPORT_PREFIX_V3, _REPORT_PREFIX_V4))


def _overlay(revision: int) -> tuple[str, str]:
    if revision == 1:
        return _REPORT_PREFIX_V1, _REPORT_PREAMBLE_V1
    if revision == 2:
        return _REPORT_PREFIX, REPORT_PREAMBLE
    if revision == 3:
        return _REPORT_PREFIX_V3, _REPORT_PREAMBLE_V3
    if revision == REPORT_TEMPLATE_REVISION:
        return _REPORT_PREFIX_V4, _REPORT_PREAMBLE_V4
    raise ValueError("Unknown publication style template revision")


def render_tex(
    canonical: str, style: PublicationStyle, *, revision: int = REPORT_TEMPLATE_REVISION
) -> str:
    """Apply a reversible deterministic overlay, including exact math escape recovery."""
    if MARKER in canonical or _ACADEMIC_PREFIX in canonical:
        raise ValueError("Canonical TeX contains a reserved publication style marker")
    if style == "academic":
        if revision == 0:
            return canonical
        if revision != ACADEMIC_REPAIR_REVISION:
            raise ValueError("Unknown Academic repair revision")
        if "\\begin{document}\n" not in canonical:
            return canonical
        repaired = _recover_report_math(canonical, revision)
        return _ACADEMIC_PREFIX + repaired if repaired != canonical else canonical
    if style != "report":
        raise ValueError("Unknown publication style")
    begin = r"\begin{document}" + "\n"
    lines = canonical.splitlines(keepends=True)
    if lines.count(begin) != 1:
        raise ValueError("Report style requires a verified document boundary")
    prefix, preamble = _overlay(revision)
    result: list[str] = [prefix]
    tables = 0
    for line in lines:
        if line == begin:
            result.append(preamble)
        if line.startswith((r"\begin{tabular}{", r"\begin{longtable}{")):
            tables += 1
        result.append(line)
        if tables and line == r"\toprule" + "\n":
            result.append(_HEADER)
        elif tables and line == r"\midrule" + "\n":
            result.append(_HEADER_END)
        if line.startswith((r"\end{tabular}", r"\end{longtable}")):
            tables -= 1
            if tables < 0:
                raise ValueError("Report style requires balanced table boundaries")
    if tables:
        raise ValueError("Report style requires balanced table boundaries")
    rendered = "".join(result)
    return _recover_report_math(rendered, revision) if revision >= 3 else rendered


def canonical_tex(rendered: str, style: PublicationStyle) -> str:
    """Reverse only a known, exact overlay; reject unknown or altered templates."""
    if style == "academic":
        if rendered.startswith(_ACADEMIC_PREFIX):
            source = _reverse_report_math(
                rendered.removeprefix(_ACADEMIC_PREFIX), ACADEMIC_REPAIR_REVISION
            )
            if render_tex(source, "academic", revision=ACADEMIC_REPAIR_REVISION) != rendered:
                raise ValueError("Academic repair does not reproduce the archived rendering")
            return source
        if MARKER in rendered or _ACADEMIC_PREFIX in rendered:
            raise ValueError("Academic TeX unexpectedly contains a publication overlay")
        return rendered
    if style != "report":
        raise ValueError("Unknown publication style")
    if rendered.startswith(_REPORT_PREFIX_V1):
        revision = 1
    elif rendered.startswith(_REPORT_PREFIX):
        revision = 2
    elif rendered.startswith(_REPORT_PREFIX_V3):
        revision = 3
    else:
        revision = REPORT_TEMPLATE_REVISION
    prefix, preamble = _overlay(revision)
    if not rendered.startswith(prefix) or rendered.count(preamble) != 1:
        raise ValueError("Unknown or altered publication style template")
    source = _reverse_report_math(rendered, revision) if revision >= 3 else rendered
    canonical = (
        source.removeprefix(prefix)
        .replace(preamble, "", 1)
        .replace(_HEADER, "")
        .replace(_HEADER_END, "")
    )
    if render_tex(canonical, "report", revision=revision) != rendered:
        raise ValueError("Publication style overlay does not reproduce the archived rendering")
    return canonical


def template_revision(canonical: str, style: PublicationStyle) -> int:
    if style == "report":
        return REPORT_TEMPLATE_REVISION
    return ACADEMIC_REPAIR_REVISION if render_tex(canonical, style) != canonical else 0


def render_key(canonical: str, style: PublicationStyle, *, revision: int | None = None) -> str:
    if revision is None:
        revision = template_revision(canonical, style)
    return hashlib.sha256(f"{style}\0{revision}\0{canonical}".encode()).hexdigest()
