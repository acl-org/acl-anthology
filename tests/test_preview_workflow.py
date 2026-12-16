"""Tests for the split preview build and deployment workflows."""

import os
from pathlib import Path
import shutil
import subprocess

import pytest
import yaml


def load_workflow(name):
    path = Path(__file__).resolve().parents[1] / ".github/workflows" / name
    return yaml.load(path.read_text(), Loader=yaml.BaseLoader)


def test_pr_edits_do_not_cancel_preview_builds():
    build = load_workflow("preview.yml")
    assert set(build["on"]) == {"push"}
    assert build["concurrency"] == {
        "group": "preview-build-${{ github.ref }}",
        "cancel-in-progress": "true",
    }


def test_preview_deployment_requires_a_successful_push_build():
    build = load_workflow("preview.yml")
    deployment = load_workflow("deploy-preview.yml")
    assert deployment["on"] == {
        "workflow_run": {"workflows": [build["name"]], "types": ["completed"]}
    }
    authorize = deployment["jobs"]["authorize"]
    assert "github.event.workflow_run.conclusion == 'success'" in authorize["if"]
    assert "github.event.workflow_run.event == 'push'" in authorize["if"]
    assert "validate" in deployment["jobs"]["deploy"]["needs"]
    assert "deploy" in deployment["jobs"]["notify"]["needs"]


@pytest.mark.parametrize("already_notified", [False, True])
def test_preview_notification_uses_current_checklist(already_notified):
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node.js is required for the preview notification tests")
    deployment = load_workflow("deploy-preview.yml")
    script = next(
        step
        for step in deployment["jobs"]["notify"]["steps"]
        if step.get("name") == "Announce preview"
    )["with"]["script"]
    setup = """
import assert from 'node:assert/strict';
const heading = 'Navigate to the preview site and check the following:';
const linkedHeading = 'Navigate to [the preview](https://preview.aclanthology.org/preview-branch) site and check the following:';
const checklist = '   - [x] Preserve this completed check';
const marker = '<!-- ingestion-preview-pr-7 -->';
const previewMarker = '<!-- add-pr-comment:preview -->';
const pr = {
  number: 7,
  title: 'Ingest SampleConf',
  body: `Closes #12.\\n\\n${alreadyNotified ? linkedHeading : heading}\\n${checklist}\\n\\nNew maintainer notes.`,
};
const context = { repo: { owner: 'sample', repo: 'anthology' } };
const updates = [];
const comments = [];
const commentUpdates = [];
const listComments = () => {};
const github = {
  rest: {
    pulls: {
      list: async args => {
        assert.deepEqual(args, {
          owner: 'sample', repo: 'anthology', head: 'sample:ingest/sample', state: 'open',
        });
        return { data: [pr] };
      },
      update: async args => { updates.push(args); },
    },
    issues: {
      listComments,
      createComment: async args => { comments.push(args); },
      updateComment: async args => { commentUpdates.push(args); },
    },
  },
  graphql: async (query, args) => {
    assert.equal(args.number, 7);
    return { repository: { pullRequest: { closingIssuesReferences: { nodes: [{
      number: 12, repository: { name: 'anthology', owner: { login: 'sample' } },
    }] } } } };
  },
  paginate: async (method, args) => {
    assert.equal(method, listComments);
    if (args.issue_number === pr.number) {
      return alreadyNotified ? [{ id: 21, body: previewMarker }] : [];
    }
    assert.equal(args.issue_number, 12);
    return alreadyNotified ? [{ body: marker }] : [];
  },
};
async function notify() {
"""
    assertions = """
}
await notify();
if (alreadyNotified) {
  assert.equal(updates.length, 0);
  assert.equal(comments.length, 0);
  assert.equal(commentUpdates.length, 1);
  assert.equal(commentUpdates[0].comment_id, 21);
} else {
  assert.equal(updates.length, 1);
  assert.equal(updates[0].body, pr.body.replace(heading, linkedHeading));
  assert.equal(comments.length, 2);
  assert.equal(comments[0].issue_number, pr.number);
  assert.ok(comments[0].body.includes(previewMarker));
  assert.equal(comments[1].issue_number, 12);
  assert.ok(comments[1].body.includes(`${linkedHeading}\\n${checklist}`));
  assert.ok(comments[1].body.includes(marker));
  assert.equal(commentUpdates.length, 0);
}
"""
    source = (
        f"const alreadyNotified = {str(already_notified).lower()};\n"
        + setup
        + script
        + assertions
    )
    subprocess.run(
        [node, "--input-type=module"],
        input=source,
        text=True,
        check=True,
        env={
            **os.environ,
            "BRANCH_NAME": "ingest/sample",
            "PREVIEW_SLUG": "preview-branch",
        },
    )
