# English papers

Load this file only for `mode=en_paper` or an English final audit.

Use the [draft length guidelines](../SKILL.md#起草与试排) to check abstract and manuscript limits and budget words by section, allowing for figures, tables and any counted end matter. Measure the full English draft directly in the target template or count words and display items by the journal's rules. Resolve length issues before the final language checks and paragraph review.

## Information order

- Abstract: problem or object, method, quantitative result, and the conclusion supported by that result.
- Introduction: established knowledge, the unresolved gap, and the paper's response. List contributions only when they are distinct.
- Methods: object, setup, conditions, parameters, procedure, and rationale needed for reproduction.
- Results: observations first, interpretation second. State why a representative operating point was selected.
  - When [drafting before measurements](../SKILL.md#先写论文后补实验), keep `<mark>` around each provisional value and use the `_sim` figures. Write the full comparison and conclusion. After measurement, replace the figures and values and rewrite any sentence the results change.
  - Below the title, add `> Highlighted values are simulated. Replace them with measured results before submission.` After the conclusion, use `## Simulated Data Sources (Delete Before Submission)` and give the calculations and assumptions in 3–5 lines. Keep the sections between them free of draft notes.
- Conclusion: answer the research question within the tested scope. Do not copy the abstract or results paragraph.
  - Keep only the numbers that support the main finding or a key comparison. When a number is needed, state the value reported in the body without adding "about" or "approximately"; otherwise use qualitative wording.
  - Define statistical criteria such as the median once in the body. In the conclusion, state the outcome (for example, "met the threshold") without restating the criterion. If a retained number is itself a statistic, keep its name (for example, "median") so it is not misread. Never drop the criterion definition from the body.

For section drafting, Discussion restructuring, or cross-section repetition checks, use [section-by-section-review.md](section-by-section-review.md) for section roles, compact method reminders, and comparison direction. A local sentence edit does not require this additional reference.

## Sentence decisions

- Put the technical subject and main verb where readers can find them. Keep passive voice when the procedure or object matters more than the actor.
- Prefer one stable term for one concept. Variation is useful only when the terms name different levels or components.
- Preserve qualifiers that define evidence, probability, scope, comparison, or measurement uncertainty.
- Replace empty metadiscourse with the actual result or relation. Keep signposting when it helps readers follow a long derivation or section; section cross-references follow the rules below.
- Break a long sentence only when it contains separable claims. Do not create short, repetitive sentences merely to vary rhythm.
- Use articles, number, tense, and comparison forms consistently; do not change a technical claim to solve a grammar problem.

## Parentheses

- Put an explanation, reason, condition, or basis of comparison that the reader needs into the sentence, and split the sentence if it grows long. Move detail needed only for reproduction to Methods, a table note, or a caption, and confirm that it is still there. Delete what has already been said.
- Keep parentheses for abbreviation definitions, units, variable values, statistical intervals beside a number, numbering, and figure, table, equation, or citation pointers. When several pile up in one paragraph, rewrite the paragraph instead of swapping them for commas or dashes. Do not use explanatory parentheses in the abstract.
- When translating, do not turn a Chinese clause into a parenthetical aside.

## Section cross-references

Readers should follow each paragraph without turning to another section. Submission requirements take precedence over the points below.

- Restate an earlier method or condition in a few words, and move up anything the reader needs now. Do not write "as mentioned above", "see Section X", or "will be discussed later", and do not attach "(Methods)" to sentence after sentence. Cite the figure, table, or equation that supports a claim.
- When a full derivation, parameter set, or supplementary result does need a pointer, state the conclusion used here first, then point to Methods or Supplementary Note X once.
- Nature Portfolio journals: no section-by-section roadmap at the end of the Introduction and no numbered section references in the main text. The final paragraph of the Introduction summarizes the major results and conclusions.
- IEEE Transactions: at most one paragraph outlining the paper at the end of the Introduction.
- Do not leave placeholders such as "[Section TBD]". Never delete necessary Methods pointers or evidence locators.

## Evidence and style

Claims such as “widely used,” “the first,” “state of the art,” or “consistently” require direct evidence and an appropriate comparison set. A citation must remain next to the claim it supports.

Read the `vocab/英文/通用.md` and `vocab/英文/论文.md` files shipped with the `style-vocab` skill when available. Read `vocab/术语.md` only when bilingual terms need alignment.

Before displaying or directly writing English paper prose in local Markdown, read the [AI-smell catalog](../../writing-router/references/ai-smell-catalog.md) and the core checks from rounds 1–3 of [Sainani sentence review](sainani-sentence-review.md). Check for removable redundancy, direct verbs instead of avoidable nominalizations, and repetition against the surrounding context. Apply these checks to drafts, translations from Chinese, and local edits within the requested passage. Full drafts, structural rewrites, final audits, and `audit_only` use the complete review appropriate to their scope.

Before writing or merging prose into the manuscript, run the strict acronym whitelist audit described in [final-audit.md](final-audit.md), including any project `术语.md` that exists. Record the references actually read in `loaded_refs`.

For a requested English sentence, paragraph, or abstract writing review, use [sainani-sentence-review.md](sainani-sentence-review.md), limited to the requested scope. For an abstract, also use its abstract checks. Findings are candidates for review; they do not authorize automatic rewrites or a whole-manuscript audit.
