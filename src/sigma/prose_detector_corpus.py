"""Provisional development-only examples, not held-out human-adjudicated gold."""

from __future__ import annotations

from sigma.prose_detector import Field, Span

# Each tuple: category, stipulated facts/context, defect, meaningful alternative.
# Comparators are category-specific controls, not a guarantee of perfect prose.
CASES = (
    (
        "forced_contrast",
        "Caching reduced median latency from 180 to 110 ms; tail latency was unchanged.",
        "This is not just a cache; it is a revolution in latency.",
        "Median latency fell from 180 to 110 ms, but tail latency was unchanged.",
    ),
    (
        "manufactured_profundity",
        "The small sample cannot estimate rare failures.",
        "Every measurement is a mirror of our ambition.",
        "The sample was too small to estimate rare failures.",
    ),
    (
        "defensive_qualification",
        "The preceding paragraph twice establishes that only one site was tested.",
        "This does not establish results outside the site, nor can it establish such results.",
        "Only one site was tested, so the results may not generalize.",
    ),
    (
        "signposting",
        "The second assay used a different reagent.",
        "The next thing to understand is the following important consideration.",
        "The second assay used a different reagent.",
    ),
    (
        "clever_heading",
        "Heading for a section analyzing sample-size sensitivity.",
        "Where the numbers find their voice",
        "Sensitivity to sample size",
    ),
    (
        "personification",
        "Outliers contradict constant variance; the scheduler retries failed jobs.",
        "The dataset begs us to reconsider our assumptions.",
        "The scheduler retries failed jobs.",
    ),
    (
        "manufactured_enthusiasm",
        "The bound improves from quadratic to n log n.",
        "An astonishing and beautiful discovery emerges.",
        "The bound improves from n² to n log n.",
    ),
    (
        "theatrical_prose",
        "The grant expires June 30; the application requires approval June 15.",
        "The clock is ticking, and the next chapter will decide everything.",
        "The grant expires June 30; the application requires approval June 15.",
    ),
    (
        "choppy_rhythm",
        "Both sites were sampled and measured; their difference persisted.",
        "We sampled. We measured. We compared. The difference persisted.",
        "We sampled both sites and compared the measurements; the difference persisted.",
    ),
    (
        "overstructure",
        "A brief maintenance finding calls for repairing loose flashing.",
        "Pillar one: observation. Pillar two: response. Pillar three: reflection.",
        "Repair the loose flashing and inspect the ceiling after the next rain.",
    ),
    (
        "excessive_neutrality",
        "Only supplier A satisfies the binding procurement requirements.",
        "Some prefer A and some B; both views deserve equal weight.",
        "A is the only supplier meeting the stated requirements.",
    ),
    (
        "artificial_symmetry",
        "A meets the budget; B exceeds it by $20.",
        "A has a cost story; B has a cost story; each story matters.",
        "A meets the budget; B exceeds it by $20.",
    ),
    (
        "empty_ending",
        "The preceding paragraph reports an unresolved leak in a roof inspection.",
        "Ultimately, the future will depend on the choices we make.",
        "Inspect the ceiling after the next rain to check whether the repair worked.",
    ),
    (
        "abstract_accumulation",
        "The upload procedure requires a checksum before acceptance.",
        "The facilitation of the implementation of verification procedures supports reliability.",
        "Run the checksum before accepting the upload.",
    ),
)


def development_seed() -> tuple[tuple[Field, ...], tuple[Span, ...], tuple[Span, ...]]:
    fields: list[Field] = []
    positives: list[Span] = []
    controls: list[Span] = []
    for category, context, defect, control in CASES:
        family = f"synthetic-{category}"
        # Context is part of the input, not an extra scored span. The prefix
        # keeps the judgments grounded; only the excerpt is annotated.
        for suffix, excerpt, labels in (
            ("defect", defect, positives),
            ("control", control, controls),
        ):
            text = f"{context}\n\n{excerpt}"
            field = Field(f"{family}-{suffix}", family, "development", "body", text)
            fields.append(field)
            labels.append(
                Span(
                    field.manuscript,
                    field.path,
                    category,
                    len(context) + 2,
                    len(text),
                    excerpt,
                )
            )
    # An overlapping occurrence may legitimately carry different categories.
    for index, category in ((0, "manufactured_enthusiasm"), (1, "empty_ending")):
        label = positives[index]
        positives.append(
            Span(label.manuscript, label.path, category, label.start, label.end, label.quote)
        )
    return tuple(fields), tuple(positives), tuple(controls)
