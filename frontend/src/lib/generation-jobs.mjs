// Polling is read-only. A queued request continues on the server after navigation.
export async function waitForGenerationJob(request, id, {active = () => true, onProgress = () => {},
  sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms)), maxPolls = 90} = {}) {
  for (let poll = 0; poll < maxPolls && active(); poll++) {
    const {data: job} = await request(`/knowledge/generation-jobs/${encodeURIComponent(id)}`);
    if (!active()) return null;
    onProgress(job);
    if (job.status === 'completed') {
      if (!job.exam_id) throw new Error('The completed job has no saved exam. Contact your administrator.');
      const {data: stored} = await request(`/knowledge/exams/${encodeURIComponent(job.exam_id)}`);
      return active() ? stored.assignment : null;
    }
    if (job.status === 'failed') {
      const error = new Error(job.error_message || 'Generation stopped. Review the course content and settings.');
      error.terminalJob = true;
      throw error;
    }
    if (!['queued', 'running'].includes(job.status)) throw new Error('Unknown generation status. Refresh Saved exams.');
    await sleep(2000);
  }
  return null;
}
