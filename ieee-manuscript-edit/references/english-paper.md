# English papers

Load this file only for `mode=en_paper` or an English final audit.

## Information order

- Abstract: problem or object, method, quantitative result, and the conclusion supported by that result.
- Introduction: established knowledge, the unresolved gap, and the paper's response. List contributions only when they are distinct.
- Methods: object, setup, conditions, parameters, procedure, and rationale needed for reproduction.
- Results: observations first, interpretation second. State why a representative operating point was selected.
- Conclusion: answer the research question within the tested scope. Do not copy the abstract or results paragraph.
  - Keep only the numbers that support the main finding or a key comparison. When a number is needed, state the value reported in the body without adding "about" or "approximately"; otherwise use qualitative wording.
  - Define statistical criteria such as the median once in the body. In the conclusion, state the outcome (for example, "met the threshold") without restating the criterion. If a retained number is itself a statistic, keep its name (for example, "median") so it is not misread. Never drop the criterion definition from the body.

For section drafting, Discussion restructuring, or cross-section repetition checks, use [section-by-section-review.md](section-by-section-review.md) for section roles, compact method reminders, and comparison direction. A local sentence edit does not require this additional reference.

## Sentence decisions

- Put the technical subject and main verb where readers can find them. Keep passive voice when the procedure or object matters more than the actor.
- Prefer one stable term for one concept. Variation is useful only when the terms name different levels or components.
- Preserve qualifiers that define evidence, probability, scope, comparison, or measurement uncertainty.
- Replace empty metadiscourse with the actual result or relation. Keep signposting when it helps readers follow a long derivation or section; numbered section cross-references follow the rules below.
- Break a long sentence only when it contains separable claims. Do not create short, repetitive sentences merely to vary rhythm.
- Use articles, number, tense, and comparison forms consistently; do not change a technical claim to solve a grammar problem.

## Section cross-references

Treat section cross-references as a separate check when drafting, revising, or auditing. The counts below are review prompts, not automatic failures.

- State a conclusion directly when one sentence suffices instead of writing "as described in Section X". Cite the figure, table, or equation that supports a claim. Check every "as mentioned above", "see Section X", and "will be discussed later"; delete it when nothing is lost.
- Nature Portfolio journals: no section-by-section roadmap at the end of the Introduction and no numbered section references in the main text. Point to details with "(Methods)" or "Supplementary Note X". The final paragraph of the Introduction summarizes the major results and conclusions.
- IEEE Transactions: at most one paragraph outlining the paper at the end of the Introduction; usually no more than two numbered section references in the body, each naming the specific model, parameter, or method it points to.
- When the target venue is unknown, apply the general principle of using few section references without imposing either venue's counts.
- Do not leave placeholders such as "[Section TBD]". Never delete necessary Methods pointers or evidence locators merely to reduce the count.

## Evidence and style

Claims such as “widely used,” “the first,” “state of the art,” or “consistently” require direct evidence and an appropriate comparison set. A citation must remain next to the claim it supports.

Read the `vocab/英文/通用.md` and `vocab/英文/论文.md` files shipped with the `style-vocab` skill when available. Read `vocab/术语.md` only when bilingual terms need alignment.

Before displaying or directly writing English paper prose in local Markdown, read the [AI-smell catalog](../../writing-router/references/ai-smell-catalog.md) and the core checks from rounds 1–3 of [Sainani sentence review](sainani-sentence-review.md). Check for removable redundancy, direct verbs instead of avoidable nominalizations, and repetition against the surrounding context. Apply these checks to drafts, translations from Chinese, and local edits within the requested passage. Full drafts, structural rewrites, final audits, and `audit_only` use the complete review appropriate to their scope.

Before writing or merging prose into the manuscript, run the strict acronym whitelist audit described in [final-audit.md](final-audit.md), including any project `术语.md` that exists. Record the references actually read in `loaded_refs`.

For a requested English sentence, paragraph, or abstract writing review, use [sainani-sentence-review.md](sainani-sentence-review.md), limited to the requested scope. For an abstract, also use its abstract checks. Findings are candidates for review; they do not authorize automatic rewrites or a whole-manuscript audit.
