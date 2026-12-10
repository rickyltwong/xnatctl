Downloading Data
================

Downloading is one of the most common operations you will perform with xnatctl.
Whether you are pulling an entire imaging session for local analysis, grabbing a
handful of scans for quality review, or fetching a specific resource like a NIFTI
conversion, xnatctl provides a dedicated command for each scenario.

xnatctl offers three download commands, each targeting a different level of the
XNAT data hierarchy. All three support streaming transfers, progress reporting,
and optional ZIP extraction. The sections below explain when to reach for each
command and walk through the most common workflows.

For the full set of flags on any command, run ``xnatctl <resource> download --help``.


Which Download Command Should You Use?
--------------------------------------

If you are unsure which command to start with, use the table below as a quick
decision guide.

.. list-table::
   :header-rows: 1
   :widths: 45 30 25

   * - Goal
     - Command
     - Key flags
   * - Download everything from a session (all scans, all resources)
     - ``session download``
     - ``-E``, ``--workers``, ``-r``, ``--exclude-resource``, ``--session-resources``
   * - Download one or more specific scans from a session
     - ``scan download``
     - ``-E``, ``--scans``, ``-r`` / ``--resource``
   * - Download a single named resource (e.g., DICOM, NIFTI, BIDS)
     - ``resource download``
     - positional ``SESSION_ID`` and ``RESOURCE_LABEL``, ``--scan``, ``--include``, ``--grep``

Start with ``session download`` when you need a full local copy. Switch to
``scan download`` when you only need a subset of scans. Use ``resource download``
when you need a specific resource type -- for example, pulling just the NIFTI
files without the raw DICOMs.


Download an Entire Session
--------------------------

The ``session download`` command retrieves all scans (and optionally
session-level resources) from a single imaging session. This is the right
starting point when you want a complete local copy of everything the scanner
produced for one visit.

Download by accession ID
~~~~~~~~~~~~~~~~~~~~~~~~

The simplest way to identify a session is by its XNAT accession ID (e.g.,
``XNAT_E00001``). Accession IDs are globally unique, so you do not need to
specify a project.

.. code-block:: console

   $ xnatctl session download -E XNAT_E00001 --out ./data

This downloads all scans as a single ZIP into ``./data/XNAT_E00001/``. To use
a more descriptive directory name, pass ``--name``.

.. code-block:: console

   $ xnatctl session download -E XNAT_E00001 --out ./data --name SESSION01

Download by session label
~~~~~~~~~~~~~~~~~~~~~~~~~

Session labels like ``SUB001_MR_20240115`` are easier to remember than accession
IDs, but they are only unique within a project. To use a label with ``-E``, you
must also provide ``-P`` so XNAT knows which project to search.

.. code-block:: console

   $ xnatctl session download -E SUB001_MR_20240115 -P MYPROJECT --out ./data

.. tip::

   If you primarily work within one project, set ``default_project`` in your
   profile so you can skip ``-P`` on every command. See :doc:`configuration`
   for profile setup details.

For a deeper explanation of how accession IDs and labels differ, see
:ref:`ids-vs-labels`.

Parallel downloads
~~~~~~~~~~~~~~~~~~

By default, ``session download`` fetches all scans in a single ZIP request
(``--workers 1``). For larger sessions or high-latency connections, you can
speed up the transfer by downloading each scan in parallel.

.. code-block:: console

   $ xnatctl session download -E XNAT_E00001 --out ./data --workers 8

Each scan is downloaded and extracted independently, so you see incremental
progress as individual scans complete.

.. tip::

   Start with ``--workers 4`` for typical institutional networks. Increase to 8
   or 16 if your XNAT server and network can handle the concurrency. Going
   beyond 16 rarely helps and may trigger server-side rate limiting.

Filtering by resource type
~~~~~~~~~~~~~~~~~~~~~~~~~~

By default, ``session download`` fetches all scan resource types (DICOM, NII,
SNAPSHOTS, etc.). Use ``-r`` to include only specific types, or
``--exclude-resource`` to skip certain types. Both flags are repeatable.

.. code-block:: console

   $ xnatctl session download -E XNAT_E00001 --out ./data -w 8 -r DICOM
   $ xnatctl session download -E XNAT_E00001 --out ./data -w 8 -r DICOM -r NII
   $ xnatctl session download -E XNAT_E00001 --out ./data -w 8 --exclude-resource SNAPSHOTS

.. note::

   ``-r`` and ``--exclude-resource`` are mutually exclusive. Resource filtering
   automatically enables the parallel download path even with ``--workers 1``.

Including session-level resources
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Session-level resources are files attached directly to the session rather than
to a specific scan -- quality control reports, processing logs, or protocol
documents. By default, ``session download`` skips these to keep downloads
focused on imaging data.

.. code-block:: console

   $ xnatctl session download -E XNAT_E00001 --out ./data --session-resources

Extracting ZIPs automatically
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

By default, downloads are saved as ZIP archives. Add ``--extract`` to extract
files into a directory structure and remove the ZIP files after successful
extraction.

.. code-block:: console

   $ xnatctl session download -E XNAT_E00001 --out ./data --extract

.. tip::

   To keep the ZIPs as backup copies alongside the extracted files, use
   ``--extract --keep-zips``.

Preview with dry run
~~~~~~~~~~~~~~~~~~~~

Before committing to a large download, preview what would happen without
transferring any data.

.. code-block:: console

   $ xnatctl session download -E XNAT_E00001 --out ./data --dry-run


Download Specific Scans
-----------------------

The ``scan download`` command fetches one or more scans from a session as a
single batched ZIP. Use this when you only need a subset of scans -- for
example, pulling just the T1-weighted anatomical for a segmentation pipeline.

Download a single scan
~~~~~~~~~~~~~~~~~~~~~~

Specify the scan number with ``--scans`` and the parent session with ``-E``.

.. code-block:: console

   $ xnatctl scan download -E XNAT_E00001 --scans 1 --out ./data

Download multiple scans
~~~~~~~~~~~~~~~~~~~~~~~

Pass a comma-separated list to ``--scans``, or use the wildcard ``'*'`` for all scans.

.. code-block:: console

   $ xnatctl scan download -E XNAT_E00001 --scans 1,2,3 --out ./data
   $ xnatctl scan download -E XNAT_E00001 --scans '*' --out ./data

Download by session label
~~~~~~~~~~~~~~~~~~~~~~~~~

Just like ``session download``, you can use a session label instead of an
accession ID by providing ``-P``.

.. code-block:: console

   $ xnatctl scan download -P MYPROJECT -E SUB001_MR_20240115 --scans 1 --out ./data

Download a specific resource type
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

By default, ``scan download`` fetches all resources for the requested scans. If
you only need one resource type, use ``-r`` / ``--resource`` to filter.

.. code-block:: console

   $ xnatctl scan download -E XNAT_E00001 --scans 1,2 --resource DICOM --out ./data

This is useful when scans have both raw DICOMs and converted NIfTI files and
you only need one format.

Extracting scan ZIPs
~~~~~~~~~~~~~~~~~~~~~

As with session downloads, you can extract and clean up in one step.

.. code-block:: console

   $ xnatctl scan download -E XNAT_E00001 --scans 1 --out ./data --extract


Download a Resource
-------------------

The ``resource download`` command gives you fine-grained control when you need
a single named resource from a session or scan. This is the most targeted
download option.

Session-level resource
~~~~~~~~~~~~~~~~~~~~~~

Pass the session accession ID and the resource label as positional arguments.

.. code-block:: console

   $ xnatctl resource download XNAT_E00001 DICOM --output-file ./dicoms.zip

Scan-level resource
~~~~~~~~~~~~~~~~~~~

To download a resource from a specific scan, add ``--scan``.

.. code-block:: console

   $ xnatctl resource download XNAT_E00001 DICOM --scan 1 --output-file ./scan1_dicoms.zip

The output is a single ZIP file written to the path you specify with
``--output-file`` (``-f``).

Selected files
~~~~~~~~~~~~~~

To pull only some files of a large resource, select them instead of passing
``--output-file``:

- ``--include GLOB`` must match a file's whole path in the resource, or its
  whole file name, so ``--include '*_T1w.nii.gz'`` finds the file at any
  depth. ``*`` also matches ``/`` and a leading dot, so ``--include '*'``
  includes dotfiles. A glob with a directory in it is anchored at the
  resource root: ``anat/*`` matches only a top-level ``anat/``, while
  ``*/anat/*`` matches an ``anat/`` at any depth. Matching is case-sensitive.
- ``--grep REGEX`` searches the file's path in the resource, directories
  included, so ``--grep '/func/'`` selects everything under a ``func/``.

Both repeat, and a file is downloaded when any of them matches. Each match is
written under its path in the resource below ``--out`` (default: the current
directory), so a BIDS layout is kept:

.. code-block:: console

   $ xnatctl resource download XNAT_E00001 BIDS --include '*neuromel*' --out ./bids
   $ ls ./bids/sub-01/ses-01/anat
   sub-01_ses-01_neuromel.json  sub-01_ses-01_neuromel.nii.gz

Add ``--dry-run`` to list the matches and their sizes without downloading:

.. code-block:: console

   $ xnatctl resource download XNAT_E00001 BIDS --grep 'neuromel|T1w' --dry-run

If nothing matches, the command says so and exits 1. Selection works at every
scope the command supports: a session, ``--scan``, ``-P`` and ``-P`` with
``-S``.

Every path comes from the server's file listing, so some files are refused
rather than written:

- on every platform: a path that is absolute, has a backslash, an empty
  segment or one made only of dots or whitespace (``..``, ``...``, a single
  space), or a control character such as a newline, or that would land
  outside ``--out`` (through a symlink inside it, or a symlink loop, for
  example).
- on Windows only, a name Windows cannot write as it is: one containing ``:``
  (a drive letter or an alternate data stream) or any of ``< > " | ? *``, one
  ending in a dot or space, or a reserved device name with or without an
  extension, spaces before the extension included (``CON``, ``PRN``,
  ``AUX``, ``NUL``, ``CONIN$``, ``CONOUT$``, ``COM1``-``COM9``,
  ``LPT1``-``LPT9``, so ``code/aux.py`` and ``nul .txt`` too).
- every row the listing gives no usable URI for, whether or not it matches,
  since its path is unknown. If no row has one, the listing itself is
  reported as unusable.
- paths listed more than once with different content, and paths that differ
  only in letter case, which would overwrite each other on Windows and macOS.
  Every file of such a set is refused.

Dotfiles and other ordinary names, such as ``.bidsignore`` or
``code/convert.py``, are written as they are. ``--dry-run`` shows each refused
file with the reason and exits 1; with ``-q`` it prints only the paths that
would download. A real run downloads the other files, lists the refused and
failed ones, and exits 1. In the dry-run table and that list, a path or reason
with a control character, such as a newline or a terminal escape, is shown
escaped the way Python writes it (``'a\nb.txt'``), never raw; JSON output
escapes it as JSON does.

When the listing has a file's MD5, the download is checked against it. A file
that does not match is reported as failed, and the command exits 1, but the
file is kept, as ``session download --verify`` keeps it: a stale catalog
checksum must not make a file impossible to fetch. Nothing is ever removed.
The JSON summary's ``files`` and ``bytes`` count only the files that
downloaded and matched, so a file kept this way is in neither; its item is
``failed``.

A failure that would repeat for every file stops the run: an expired or
rejected login, a server that cannot be reached, a connection that times out,
or retries that run out on HTTP 429, 502, 503 or 504. The files not reached
are reported as not attempted, and the exit code is that error's. A file whose
retries run out on HTTP 500, or that times out while streaming, fails on its
own.


JSON Output
-----------

Add ``-o json`` to ``session download``, ``scan download``, or
``resource download`` and each prints a single ``TransferSummary`` JSON object
to stdout once the transfer finishes -- progress and success/error text stay
on stderr, so the two never interleave. ``--dry-run -o json`` prints the plan
instead of running the transfer: an object with ``"operation": "download"`` and
``"dry_run": true``. For ``resource download --include``/``--grep``, the plan's
``files`` array has one ``{"path", "size", "error"}`` entry per selected file,
where ``error`` says why a file would be refused, or is ``null``.

.. code-block:: console

   $ xnatctl session download -E XNAT_E00001 --out ./data -o json
   {
     "operation": "download",
     "session_id": "XNAT_E00001",
     "project": "MYPROJECT",
     "output_dir": "./data/XNAT_E00001",
     "source": null,
     "scans": 4,
     "files": 128,
     "bytes": null,
     "duration_seconds": 12.4,
     "status": "success",
     "items": [
       {"id": "1", "status": "success", "error": null},
       {"id": "2", "status": "success", "error": null}
     ],
     "verification": null
   }

.. list-table::
   :header-rows: 1
   :widths: 20 20 60

   * - Field
     - Type
     - Meaning
   * - ``operation``
     - string
     - ``"download"`` or ``"upload"``.
   * - ``session_id``
     - string or null
     - The session the transfer targeted, when applicable.
   * - ``project``
     - string or null
     - The project the transfer targeted, when known.
   * - ``output_dir`` / ``source``
     - string or null
     - Where files landed (downloads) or came from (uploads).
   * - ``scans``
     - integer or null
     - Number of distinct scans covered, deduplicated (a scan touched by
       several resource requests still counts once). ``null`` when the
       command has no way to know the count -- the sequential single-ZIP
       ``session download`` path and ``scan download --scans '*'`` don't enumerate
       scans up front.
   * - ``files`` / ``bytes``
     - integer or null
     - The count/size actually transferred -- never an approximation of what
       was merely attempted. ``null`` whenever the underlying summary
       doesn't track transferred-vs-attempted separately (for example, a
       partially-failed batch whose summary only has a combined total).
   * - ``duration_seconds``
     - number
     - Wall-clock time the command spent on the transfer.
   * - ``status``
     - string
     - ``"success"``, ``"partial"`` (some items failed), or ``"failed"``
       (nothing succeeded). Exit code always agrees: ``0`` for ``"success"``,
       non-zero otherwise.
   * - ``items``
     - array
     - Results for each unit the command tracks separately:
       ``{"id", "status", "error"}``. ``session download`` reports one item
       per scan (deduplicated across resource requests); ``scan download``
       and a whole-resource ``resource download`` are a single atomic
       request, so ``items`` has exactly one entry, identified by what was
       requested (e.g. the scan spec ``"1,2"`` or ``"ALL"``) rather than by
       individual scan IDs. ``resource download --include``/``--grep``
       reports one item per selected file.
   * - ``verification``
     - object or null
     - Present only with ``--verify``; see below.

This shape is part of the :doc:`stability` contract for ``--output json``:
existing fields keep their name, type, and meaning, and new fields may be
added at any time.

Item id forms
~~~~~~~~~~~~~

What ``items[].id`` identifies depends on the command and, for
``session download``, on which path within it produced the item. This table
covers every command that emits ``TransferSummary`` (download and upload
alike).

.. list-table::
   :header-rows: 1
   :widths: 30 30 40

   * - Command
     - ``id`` form
     - When it appears
   * - ``session download`` (parallel path)
     - the scan ID, e.g. ``"1"``
     - One item per scan, deduplicated across resource requests -- see
       above. Used whenever ``--workers`` > 1, or ``-r``/``--exclude-resource``
       is given.
   * - ``session download`` (sequential path)
     - ``"archive"``
     - The single-ZIP fallback path (``--workers 1``, no resource filter)
       has no per-scan breakdown, so a successful download is one
       ``"archive"`` item rather than zero items -- otherwise a session
       resource failing alongside it (below) would have nothing to weigh
       its "partial" verdict against.
   * - ``session download --session-resources``
     - ``"resource:{label}"``, e.g. ``"resource:QC"``
     - One item per requested session-level resource.
   * - ``session download --session-resources`` (listing failure)
     - ``"resources"``
     - The up-front call that finds out *which* session resources exist
       failed **and** the download itself failed too. Since neither call
       told us the full requested set, per-label items can't be produced
       for what's missing -- this one item reports that instead of the
       request silently vanishing. Any resource that landed *before* the
       download's own failure still gets its own ``"resource:{label}"``
       success item alongside it, so the run can read "partial" rather
       than a flat "failed" when something really did succeed. If the
       download succeeded outright (its own internal listing worked),
       per-label ``"resource:{label}"`` success items are reported for
       everything, with no ``"resources"`` item at all.
   * - ``scan download``
     - the requested scan spec, e.g. ``"1,2"`` or ``"ALL"``
     - Always exactly one item -- see :ref:`scan-download-single-item`
       below.
   * - ``resource download`` (whole resource, ``--output-file``)
     - the resource label, e.g. ``"NIFTI"``
     - Always exactly one item (one resource per invocation).
   * - ``resource download --include``/``--grep``
     - each selected file's path in the resource, e.g.
       ``"sub-01/ses-01/anat/sub-01_ses-01_T1w.nii.gz"``
     - One item per selected file, refused and not-attempted files included.
       If the listing fails or nothing matches, one failed item with the
       resource label.
   * - ``session upload`` (single archive)
     - the archive's file name, e.g. ``"archive.zip"``
     - Always exactly one item.
   * - ``session upload`` (directory, REST batch transport)
     - ``"batches"``
     - One aggregate item covering every batch -- see the
       :doc:`uploading` JSON section for why this isn't split per batch.
   * - ``session upload --mode gradual``
     - ``"gradual-dicom"``
     - Always exactly one item.
   * - ``session upload-dicom`` (C-STORE)
     - ``"{host}:{port}"``, e.g. ``"xnat.example.org:8104"``
     - Always exactly one item. A pre-flight rejection (a file instead of a
       directory, or an invalid ``--tls-*`` combination) uses the source
       path instead, since the host/port aren't the problem in those cases.
       ``--host``/``--called-aet`` are required Click options, so a missing
       one is rejected before the command body -- and any JSON output --
       ever runs.
   * - ``resource upload``
     - the resource label, e.g. ``"NIFTI"``
     - Always exactly one item.
   * - ``session download``, on an unhandled exception
     - ``"session"``
     - An exception during verification or ZIP extraction (after the
       download itself already reported some items) adds one more failed
       ``"session"`` item alongside whatever already succeeded, rather than
       replacing them.

.. _scan-download-single-item:

``scan download``'s single-item shape
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

``scan download`` fetches every requested scan in one batched ZIP request
that succeeds or fails as a whole -- there is no per-scan outcome to report.
Its summary reflects that:

.. code-block:: console

   $ xnatctl scan download -E XNAT_E00001 --scans 1,2 --out ./data -o json
   {
     "operation": "download",
     "session_id": "XNAT_E00001",
     "scans": 2,
     "files": 12,
     "bytes": 4194304,
     "status": "success",
     "items": [
       {"id": "1,2", "status": "success", "error": null}
     ],
     "...": "..."
   }

``scans`` is the number of scan IDs requested, or ``null`` for ``--scans '*'``
(the count isn't known without enumerating the session first).

Verification in JSON output
~~~~~~~~~~~~~~~~~~~~~~~~~~~

``--verify -o json`` folds the checksum verification report into the
summary's ``verification`` field instead of printing it separately:

.. code-block:: console

   $ xnatctl session download -E XNAT_E00001 --out ./data --verify -o json
   {
     "...": "... the same TransferSummary fields as above ...",
     "verification": {
       "matched": 128,
       "mismatched": [],
       "missing_local": [],
       "missing_remote": [],
       "unverifiable": [],
       "collisions": []
     }
   }

A verification failure sets ``status`` to ``"failed"`` and the command exits
non-zero, same as without ``-o json``. Failures are a mismatch, a missing
file, a collision, or a run where nothing was actually verified: the server
had no checksums on record for anything downloaded, or its manifest listed
nothing at all for a scope with files on disk.


Understanding the Output Directory Structure
--------------------------------------------

After downloading and extracting a session with ``--extract``, your local
directory mirrors the XNAT data hierarchy. Understanding this layout helps you
write scripts that process downloaded data reliably.

A parallel session download (``--workers > 1``, or ``-r`` / ``--exclude-resource``)
produces the following structure. Each scan may contain multiple resource types.

.. code-block:: text

   ./data/
   +-- XNAT_E00001/
       +-- scans/
           +-- 1/
           |   +-- resources/
           |       +-- DICOM/
           |       |   +-- files/
           |       |       +-- 0001.dcm
           |       |       +-- 0002.dcm
           |       +-- SNAPSHOTS/
           |           +-- files/
           |               +-- snap_t1.jpg
           +-- 2/
           |   +-- resources/
           |       +-- DICOM/
           |       |   +-- files/
           |       |       +-- 0001.dcm
           |       +-- NII/
           |           +-- files/
           |               +-- bold.nii.gz
           +-- 3/
               +-- resources/
                   +-- DICOM/
                       +-- files/
                           +-- 0001.dcm

The general path pattern is always:

.. code-block:: text

   {output_dir}/{session}/scans/{scan_id}/resources/{resource_label}/files/

If you also passed ``--session-resources``, session-level resources appear
alongside the ``scans/`` directory:

.. code-block:: text

   ./data/
   +-- XNAT_E00001/
       +-- scans/
       |   +-- 1/
       |   +-- 2/
       +-- resources/
           +-- QC/
           |   +-- report.pdf
           +-- PROTOCOLS/
               +-- protocol.pdf

.. tip::

   You can rely on the ``scans/{scan_id}/resources/{label}/files/`` path
   convention when writing processing scripts. This layout is consistent across
   parallel downloads and matches the structure expected by XNAT's compressed
   uploader for round-trip workflows.


Troubleshooting
---------------

401 Unauthorized
~~~~~~~~~~~~~~~~

A 401 error means your session token has expired or was never created. XNAT
session tokens expire after 15 minutes of inactivity. Re-authenticate and
verify your identity before retrying.

.. code-block:: console

   $ xnatctl auth login
   $ xnatctl whoami

If you are running downloads in a script or CI pipeline, make sure ``XNAT_USER``
and ``XNAT_PASS`` environment variables are set so xnatctl can re-authenticate
automatically. See :doc:`configuration` for details.

Session label cannot be resolved
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

If you pass a session label to ``-E`` without ``-P`` (and without
``default_project`` in your profile), XNAT cannot resolve the label because
labels are only unique within a project. You will see "Session not found."

.. code-block:: console

   # Option 1: pass -P explicitly
   $ xnatctl session download -E SUB001_MR_20240115 -P MYPROJECT --out ./data

   # Option 2: set default_project in your profile
   $ xnatctl config add-profile default --project MYPROJECT

.. note::

   When ``-P`` is omitted and no ``default_project`` is configured, the ``-E``
   value is sent directly to ``/data/experiments/{value}``, which only accepts
   globally unique accession IDs (e.g., ``XNAT_E00001``). See
   :ref:`ids-vs-labels` for the full explanation.

Slow downloads
~~~~~~~~~~~~~~

Large imaging sessions can take a long time to download over institutional
networks. Try increasing parallelism to saturate available bandwidth.

.. code-block:: console

   $ xnatctl session download -E XNAT_E00001 --out ./data --workers 8

.. warning::

   Setting ``--workers`` too high (e.g., 32+) may overwhelm the XNAT server or
   trigger rate limiting. If you see intermittent failures at high worker counts,
   reduce the number.

Incomplete downloads
~~~~~~~~~~~~~~~~~~~~

If a download is interrupted by a network timeout or dropped connection, you can
safely re-run the same command. xnatctl overwrites partial files from the
previous attempt, making downloads effectively idempotent.

.. code-block:: console

   $ xnatctl session download -E XNAT_E00001 --out ./data --workers 8

.. tip::

   For very large sessions on unreliable networks, consider downloading scans
   individually with ``scan download --scans <id>`` so you can retry only the scans
   that failed rather than re-downloading the entire session.

.. note::

   To copy data directly between two XNAT servers without downloading to your
   local machine, use ``project transfer`` instead. See :doc:`transferring`.
