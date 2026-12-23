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

## Static vector scenes

- [schematic-figure](https://github.com/lgwrightlab/schematic-figure/tree/09d8b6e98d04b91de6e8b6632b3356b9fc237417/.claude/skills/schematic-figure/foundation/engine) (MIT). Adapted the projection basis and visible faces of `geo.js` for a standalone camera and SVG shapes in `scripts/scene.mjs`. No browser engine or bundled fonts.
- [Diorama](https://github.com/educlopez/diorama/blob/be15bd8d6b4bc91beda65bd45ca832c1155c4220/skills/diorama/kit/diorama.js) (MIT). Adapted centre depth, separating planes and overlap ordering to z-up object bounds. No animation or interaction code.
- [Isora city assets](https://github.com/devlos0322/isora/blob/ce6d85498897a5645d3df47411a79fa706ccc3f8/packages/assets/src/city.ts) ([CC0 1.0](https://creativecommons.org/publicdomain/zero/1.0/)). The low-rise facade and rooftop layout informed the grouped window paths and example. No Isora runtime code.

Both MIT projects use the terms below.

```text
MIT License

Copyright (c) 2026 Jinchen Zhao, Logan Wright (LGW Lab, Yale University)

Copyright (c) 2026 Eduardo Calvo

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```
