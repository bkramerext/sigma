"""Presentation-only, reversible TeX overlay for accepted SIGMA manuscripts."""

import hashlib

from sigma.publication_styles import PublicationStyle

REPORT_TEMPLATE_REVISION = 2
MARKER = "% SIGMA REPORT STYLE"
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


def uses_static_fonts(tex: str) -> bool:
    return tex.startswith(_REPORT_PREFIX)


def _overlay(revision: int) -> tuple[str, str]:
    if revision == 1:
        return _REPORT_PREFIX_V1, _REPORT_PREAMBLE_V1
    if revision == REPORT_TEMPLATE_REVISION:
        return _REPORT_PREFIX, REPORT_PREAMBLE
    raise ValueError("Unknown publication style template revision")


def render_tex(
    canonical: str, style: PublicationStyle, *, revision: int = REPORT_TEMPLATE_REVISION
) -> str:
    """Apply a deterministic overlay without rewriting any authored TeX line."""
    if MARKER in canonical:
        raise ValueError("Canonical TeX contains a reserved publication style marker")
    if style == "academic":
        return canonical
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
    return "".join(result)


def canonical_tex(rendered: str, style: PublicationStyle) -> str:
    """Reverse only a known, exact overlay; reject unknown or altered templates."""
    if style == "academic":
        if MARKER in rendered:
            raise ValueError("Academic TeX unexpectedly contains a Report overlay")
        return rendered
    if style != "report":
        raise ValueError("Unknown publication style")
    revision = 1 if rendered.startswith(_REPORT_PREFIX_V1) else REPORT_TEMPLATE_REVISION
    prefix, preamble = _overlay(revision)
    if not rendered.startswith(prefix) or rendered.count(preamble) != 1:
        raise ValueError("Unknown or altered publication style template")
    canonical = (
        rendered.removeprefix(prefix)
        .replace(preamble, "", 1)
        .replace(_HEADER, "")
        .replace(_HEADER_END, "")
    )
    if render_tex(canonical, "report", revision=revision) != rendered:
        raise ValueError("Publication style overlay does not reproduce the archived rendering")
    return canonical


def render_key(
    canonical: str, style: PublicationStyle, *, revision: int = REPORT_TEMPLATE_REVISION
) -> str:
    revision = revision if style == "report" else 0
    return hashlib.sha256(f"{style}\0{revision}\0{canonical}".encode()).hexdigest()
