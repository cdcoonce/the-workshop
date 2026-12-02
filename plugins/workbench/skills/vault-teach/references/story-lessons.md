# Story lessons — the lesson format

A lesson is a **step-through story**: one self-contained HTML page where a single picture stays on screen and changes as Charles steps, with each step's text explaining only that change. Read this before writing any lesson.

**Why this format.** Prose lessons with no pictures were the first format. Static figures embedded in a prose lesson were tried on 2026-12-02 and rejected by Charles: "the visuals don't tell a story and so I'm just looking at images with no context." The prose still carried the argument and the figures sat beside it. The same lesson rebuilt as a step-through was accepted. The lesson is the picture changing; text serves the frame.

**Reference build.** `school/courses/cse511/learning/lessons/0004-key-order-is-the-encodings-order.html` in the vault is the accepted example. Copy its shell (layout, step engine, navigation, theming, compare and predict helpers) and replace the stage and the steps. If it has moved, build from the rules below.

## The two files of a lesson

- **`lessons/NNNN-slug.html`** — the story. This is what Charles works through.
- **`lessons/NNNN-slug.md`** — the vault note beside it, same slug. It carries frontmatter, the one-sentence thesis, a "Start here" link to the story as its first content, the sources, the reference text, the retrieval check and the status line. It is the graph anchor and the searchable record, not the teaching surface.

## Rules for the story

1. **One persistent stage.** Pick the one object the concept is about (a column of keys, a tree, a buffer pool, a message path) and keep it on screen for every step. Steps mutate it: reorder, highlight, move a cursor, add, remove. A sequence of unrelated images is a slide deck, not a story.
2. **One change per step.** Each step does one thing to the stage, and its text explains that one thing in two or three sentences. The step title states the step's conclusion.
3. **Follow an arc.** Start from the picture Charles would already have in his head. Show the mechanism. Let the mechanism break that picture on screen. Show the consequence on a real case. Then change one variable and show the outcome flip. End on the work transfer.
4. **Real instance values.** Use actual ids, keys, page numbers and names from the sources, never placeholder labels. Charles's drill records show abstract statements missed and the same idea with real instance data landing every time.
5. **Compute, don't draw.** Where the concept is a mechanism, run it in the page (a real sort, a real scan loop, a real split) and render the result, so the picture cannot disagree with the claim.
6. **Predict before reveal.** At least two steps stop and ask Charles to commit to a prediction by clicking the stage or choosing an answer, then show what happens. These are retrieval practice inside the lesson and feed the same signal as the end-of-lesson check.
7. **Seven to twelve steps.** Fewer means the lesson is a figure with captions. More means it teaches more than one thing: split it.
8. **Same boundaries as any lesson.** Cite sources, and hold the same line on graded work: show the property and the failure, not the solution to an individual assignment.

## Build constraints

- One self-contained file: inline CSS and JS, no CDN, no network, no build step.
- Next and Back buttons, arrow keys, a step counter, and progress dots.
- Light and dark via `prefers-color-scheme`; animation off under `prefers-reduced-motion`.
- Animate position changes so a reorder is seen as movement, not a cut.
- Keep the narration column and the stage side by side on a wide pane, stacked on a narrow one.

## The retrieval check in the note

The note's retrieval questions must not repeat anything the story revealed. Ask for transfer: a variable the story did not change, a sketch of the stage from memory, or the work case. If a story step answers a question, replace the question.

## Verify before handing over

- Open the page in a browser and drive every step, including each prediction path. No console errors.
- Look at the rendered steps, not only the code.
- Check that each computed state matches the claim the note makes about it.

## When a story does not fit

A concept with no mechanism and no structure (a naming convention, a list of definitions) may stay a prose note. Say so in the note with a line `Story: none — <reason>`. Treat this as the exception that needs a reason, not the default.
