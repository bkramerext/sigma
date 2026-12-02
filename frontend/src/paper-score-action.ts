export type ScoreEligibility = {
  total: number;
  rubric_version: number;
  editorial_assessment?: { disposition: string; coverage_status: string };
};

/** Preserve legacy numerical semantics; never promote unverified v4 coverage. */
export function preferredPaperScore(score: ScoreEligibility | null | undefined, threshold: number): boolean {
  if (!score || score.total < threshold) return false;
  if (score.rubric_version < 4) return true;
  const assessment = score.editorial_assessment;
  return assessment?.coverage_status === 'bounded_review'
    && (assessment.disposition === 'useful' || assessment.disposition === 'useful_partial');
}

/** A saved score is something to view, not a reason to spend again. */
export function activatePaperScoreStep(
  hasSavedScore: boolean,
  showScore: () => void,
  score: () => void,
): void {
  if (hasSavedScore) showScore();
  else score();
}
