"""Direct CLI entry; implementation lives in the sibling package."""
import sys

if __name__ == '__main__':
    # Keep the installed file manifest intact even when invoked without -B.
    sys.dont_write_bytecode = True
    from zotero_library.cli import main

    raise SystemExit(main())
