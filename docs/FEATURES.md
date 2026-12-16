# Features in detail

The [README](../README.md) has the short version.

- **Board, list, overview and contacts** over your tracker, with durable saves. Edits queue and conflicts are shown instead of overwritten. In Excel mode, edits wait while the workbook is open.
- **Search and review** reads public employer systems, web search and job feeds. The owner gets a newest-first To review list of matching, open postings dated within 14 days. **Add to tracker** adds a job as Tracked with “Being scored” in Notes. **Skip** records a permanent skip and can include a note.
- **Scores and stars.** List, Board and Top opportunities show a 1.0 to 5.0 score and an action. The bands start at 4.5 for Apply now, 4.0 for Worth applying, 3.5 for Only with a reason, and 3.0 for Worth a look. Lower scores and postings outside your work rules show Skip. Unscored jobs show Not scored yet. The drawer shows quoted reasons and main requirements with evidence titles. Highest score first puts starred jobs first, then sorts by score and date. With SQLite you can star or unstar a job.
- **Review a posting.** Paste text or add photos, review requirements and gaps, then ask for a CV or letter.
- **Evidence first**: the model is asked to use entries in `evidence/` that are marked `verified` or `stated`, `public-safe: yes`
  and have CV-ready wording, and to list each factual claim with its evidence IDs. The app checks that cited IDs are eligible
  and each listed claim string appears in the document. It does not check that every factual sentence is listed or that the
  cited evidence supports a claim. A human must review every line before using the draft.
- **Easy to read**: CV Word files aim for one page, with clear section headings and dates on the right,
  with Summary, optional Technical Skills, Experience, Selected Projects and fixed education/language sections in that order.
  Profile links come from `owner_links` and are clickable in Word; they never enter the AI prompt.
  The default `cv_skills_placement: "tools_tested"` shows Technical Skills after Summary only when at least
  `cv_tools_tested_min` (default 2) must requirements mention skills from `cv_tool_groups` (default Data and Tools).
  Use `"end"` for the previous Skills placement. Projects may supply a checked `- project: Title` evidence line.
  Trimming to one page deletes whole lines or Summary sentences only (page 2 only as a last resort), never rewording anything.
- **One page**: the AI is asked for at most 520 words and the app rejects anything over 600. `cv_onepage.py` trims an
  existing CV toward one page by deleting lines or Summary sentences only (nothing is reworded, and a check refuses anything that was not already there). A second page is possible as a last resort; inspect the exported layout.
- **Cover letters need a sentiment** (or an explicit choice to go without), and the sentiment only changes tone.
- **Documents**: one tab lists your CVs (`work/CV_*.docx`), cover letters (`work/CL_*.docx`) and reports (`work/report-*.md`)
  plus separate CV rationale notes (`<CV file stem>_notes.md`, using the existing `report` kind).
  Notes describe posting priorities, section choices and evidence gaps and have their own download beside the CV;
  older CV records without rationale still export without notes. Notes never enter the CV.
  Downloads work on phones; reports can be read on the page and downloaded as .md or .docx. Exported files are clean
  (no header, banner or note lines; letters are plain paragraphs), files that still contain notes are labelled, and a job's
  detail links its CV and letter and has **Write a cover letter**. See `examples/` for a fictional letter and report.
- **No auto-apply, no sending.** It never submits applications or messages. You press the buttons.
