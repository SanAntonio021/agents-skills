# Word delivery QA checklist

Use this checklist when the deliverable needs accessibility review, privacy/redaction, or metadata
cleanup (including reusing another person's `.docx` for a new external deliverable). It is an optional
final pass, not a second document-generation flow.

## Accessibility

- Confirm heading levels form a readable hierarchy and are not used only for visual size.
- Confirm tables have meaningful header rows and no information is conveyed by color alone.
- Confirm images have useful alt text or are marked decorative when they carry no information.
- Confirm reading order, language metadata, and sufficient contrast where the target viewer supports
  those checks.

## Privacy and redaction

- Search the visible text, headers, footers, comments, tracked changes, document properties, and
  embedded files for names, contact details, local paths, credentials, and other user data.
- Treat redaction as removal from the package, not white text or a black rectangle over the original.
- Reopen the resulting package and search its unzipped XML and relationships after redaction.
- Preserve a separate original and record what was removed; do not overwrite the source by default.

## Metadata and handoff

- When creating a new external deliverable from another person's `.docx` template, clean or normalize
  inherited `docProps/core.xml` author (`dc:creator`, `cp:lastModifiedBy`) and stale dates before PDF
  export; remove company, template, revision, or custom properties when requested or required by
  delivery policy.
- Check comments, tracked changes, hidden text, and unused embedded objects before release.
- Verify the final filename, requested output format and package after cleanup. Render again only
  when cleanup affects layout or the user requested layout checks; inspect the affected scope and
  verify page count when it is part of the request. Metadata-only cleanup does not trigger rendering.
- Report any check that could not be performed instead of claiming a clean delivery.
