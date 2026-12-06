export type PaperStageProgressMetadata = {
  stage?: string | null;
  resume_stage?: string | null;
  editorial_stage_version?: number | null;
};

export type PaperStageDefinition = {
  label: string;
  stages: readonly string[];
};

const LEGACY_PAPER_STAGES: readonly PaperStageDefinition[] = [
  { label: 'Starting', stages: ['queued'] },
  { label: 'Review publication standards', stages: ['snapshot', 'source_material', 'publication_compilation'] },
  { label: 'Extract evidence', stages: ['evidence', 'consolidation'] },
  { label: 'Planning', stages: ['planning'] },
  { label: 'Write sections', stages: ['writing', 'sections'] },
  { label: 'Validate', stages: ['validation'] },
  { label: 'Proofread', stages: ['proofreading'] },
  { label: 'Generate PDF', stages: ['compile', 'pdf_check'] },
  { label: 'Score', stages: ['scoring', 'score_failed'] },
  { label: 'Finish', stages: ['finishing', 'complete'] },
];

const EDITORIAL_PAPER_STAGES: readonly PaperStageDefinition[] = [
  ...LEGACY_PAPER_STAGES.slice(0, 5),
  { label: 'Editorial Revision', stages: ['editorial_revision'] },
  ...LEGACY_PAPER_STAGES.slice(5),
];

export function paperUsesEditorialRevision(progress?: PaperStageProgressMetadata | null): boolean {
  return progress?.editorial_stage_version === 1 ||
    progress?.stage === 'editorial_revision' ||
    progress?.resume_stage === 'editorial_revision';
}

export function paperStagesForProgress(progress?: PaperStageProgressMetadata | null): readonly PaperStageDefinition[] {
  return paperUsesEditorialRevision(progress) ? EDITORIAL_PAPER_STAGES : LEGACY_PAPER_STAGES;
}

export function paperScoreStep(progress?: PaperStageProgressMetadata | null): number {
  return paperUsesEditorialRevision(progress) ? 9 : 8;
}

export function paperStepIsEditorialRevision(step: number, progress?: PaperStageProgressMetadata | null): boolean {
  return paperUsesEditorialRevision(progress) && step === 5;
}

const LEGACY_UNFINISHED_STAGES: readonly (string | null)[] = [
  'started', 'review', 'evidence', 'planning', 'writing', 'validation', 'typesetting', 'pdf', null, null,
];

const EDITORIAL_UNFINISHED_STAGES: readonly (string | null)[] = [
  'started', 'review', 'evidence', 'planning', 'writing', null, 'validation', 'typesetting', 'pdf', null, null,
];

export function paperUnfinishedStagesForProgress(progress?: PaperStageProgressMetadata | null): readonly (string | null)[] {
  return paperUsesEditorialRevision(progress) ? EDITORIAL_UNFINISHED_STAGES : LEGACY_UNFINISHED_STAGES;
}
