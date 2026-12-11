# Third-party notices

## Liberation Serif 2.1.5

- Project: Liberation Fonts
- Source: https://github.com/liberationfonts/liberation-fonts
- Pinned source commit: `49e1358e4017577429c9f8c39a3e6e879093264e`
- Binary release archive: `liberation-fonts-ttf-2.1.5.tar.gz`
- License: SIL Open Font License 1.1
- Local license copy: `assets/fonts/LICENSE`

The four bundled Liberation Serif TTF files are process-local fallback assets.
The skill does not install them into the operating system.

## Paul Tol colour schemes

- Project: Paul Tol colour schemes
- Source: https://sronpersonalpages.nl/~pault/
- Local use: static high-contrast, bright, muted, and nightfall values
- Upstream code license: BSD 3-Clause

The color values are stored locally so an upstream edit cannot change a paper's
confirmed figure color map.

## K-Dense scientific-visualization

- Project: K-Dense scientific-visualization skill
- Source: https://github.com/K-Dense-AI/claude-scientific-skills
- Pinned commit: `13385c7c4db02fdcc84a020752c07cce91ef780e`
- License: MIT

Only the palette-routing, export-manifest, and audit concepts were absorbed.
The upstream Matplotlib style itself is not copied because its font, open-axis,
outward-tick, and margin choices conflict with this skill's IEEE profile.

## JYS1025 paper-figure (conceptual design reference)

- Project: paper-figure
- Source: https://github.com/JYS1025/paper-figure
- Reference commit: `8150c7e29c392c77f1cb128655bd8149d3f13880`
- License: MIT (`Copyright (c) 2026 JYS1025`)

Only the publication-width typography audit concept, top-level native connector
gluing diagnostics, and conservative `lxml` local-patching principles were
referenced when designing `scripts/pptx_paper_schematic.py`. The upstream
Node/Presentations runtime, image-first mandatory drafting requirement, and
bundled XSD validator were not copied; `scripts/pptx_paper_schematic.py` is
independently implemented in Python and delegates XSD and native PowerPoint
verification to the local `pptx` skill.

## jing1312 nature-figure-skill (conceptual checklist reference)

- Project: nature-figure-skill
- Source: https://github.com/jing1312/nature-figure-skill
- Reference commit: `cb233215d6d9dbb25956c27c19b86377c1e9353e`
- License: MIT (`Copyright (c) 2026 Yuan Yizhe`; `Copyright (c) 2026 jing1312`)

Only the structure of its pre-submission figure checklist was referenced when
writing `references/nature-figure-spec.md`. No code, templates, palettes or the
FigureForge editor were copied. All hard requirements in that file are taken
from the official Nature research figure guide.
