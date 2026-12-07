import test from 'node:test';
import assert from 'node:assert/strict';
import {waitForGenerationJob} from '../src/lib/generation-jobs.mjs';

test('queued generation polls with GETs and retrieves only the completed saved exam', async () => {
  const calls = [], progress = [];
  const replies = [{status: 'queued'}, {status: 'running'}, {status: 'completed', exam_id: 'exam-1'}, {assignment: {exam: {exam_id: 'exam-1'}}}];
  const result = await waitForGenerationJob(async (path, options) => {
    calls.push(path); assert.equal(options, undefined); return {data: replies.shift()};
  }, 'job-1', {sleep: async () => {}, onProgress: (job) => progress.push(job.status)});
  assert.equal(result.exam.exam_id, 'exam-1');
  assert.deepEqual(progress, ['queued', 'running', 'completed']);
  assert.equal(calls.at(-1), '/knowledge/exams/exam-1');
});

test('failed jobs expose their reason and waiting can end without cancelling the server job', async () => {
  await assert.rejects(waitForGenerationJob(async () => ({data: {status: 'failed', error_message: 'More material needed'}}), 'job'),
    (error) => error.terminalJob && error.message === 'More material needed');
  let active = true, calls = 0;
  assert.equal(await waitForGenerationJob(async () => {calls++; active = false; return {data: {status: 'completed', exam_id: 'secret'}};}, 'job', {active: () => active}), null);
  assert.equal(calls, 1);
  assert.equal(await waitForGenerationJob(async () => ({data: {status: 'queued'}}), 'job', {sleep: async () => {}, maxPolls: 2}), null);
});
