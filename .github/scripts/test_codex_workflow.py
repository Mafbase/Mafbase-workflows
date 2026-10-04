import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import codex_doctor as doctor
import codex_workflow as workflow


class WorkflowTests(unittest.TestCase):
    def event(self, name="issue_comment", association="MEMBER", body="@codex fix this"):
        author = {"author_association": association, "body": body, "user": {"login": "dev"}}
        issue = {"number": 7, "title": body, "body": "description"}
        if name == "issue_comment":
            return {"comment": author, "issue": issue}
        if name == "pull_request_review_comment":
            return {"comment": author, "pull_request": {"number": 7}}
        if name == "pull_request_review":
            return {"review": author, "pull_request": {"number": 7}}
        return {"issue": {**issue, **author, "title": body}}

    def test_all_supported_mentions(self):
        for name in ["issue_comment", "issues", "pull_request_review", "pull_request_review_comment"]:
            with self.subTest(name=name):
                self.assertEqual(workflow.request_context(self.event(name), name)[0], "dev")

    def test_issue_comment_on_pr_is_resolved_as_pr(self):
        event = self.event()
        event["issue"]["pull_request"] = {"url": "https://api.github.com/repos/org/repo/pulls/7"}
        self.assertTrue(workflow.request_context(event, "issue_comment")[3])

    def test_untrusted_mentions_are_rejected(self):
        for association in ["NONE", "FIRST_TIMER", "CONTRIBUTOR"]:
            with self.subTest(association=association), self.assertRaises(ValueError):
                workflow.request_context(self.event(association=association), "issue_comment")

    def test_missing_mention_is_rejected(self):
        with self.assertRaises(ValueError):
            workflow.request_context(self.event(body="please fix this"), "issue_comment")

    def test_only_added_lines_can_receive_inline_comments(self):
        diff = "diff --git a/a.py b/a.py\n--- a/a.py\n+++ b/a.py\n@@ -8,3 +8,4 @@\n context\n-old\n+new\n+more\n context\ndiff --git a/b.py b/b.py\n--- a/b.py\n+++ b/b.py\n@@ -0,0 +1 @@\n+new file\n"
        self.assertEqual(workflow.changed_lines(diff), {"a.py": {9, 10}, "b.py": {1}})

    @patch.object(workflow, "gh_api")
    def test_fork_is_rejected_before_codex(self, api):
        api.return_value = {"head": {"repo": {"full_name": "outside/fork"}}}
        with self.assertRaises(ValueError):
            workflow.pr_context("org/repo", 7)

    @patch.object(workflow, "gh_api")
    def test_closed_pr_is_rejected(self, api):
        api.return_value = {"head": {"repo": {"full_name": "org/repo"}}, "state": "closed"}
        with self.assertRaises(ValueError):
            workflow.pr_context("org/repo", 7)

    @patch.object(workflow, "run_codex")
    @patch.object(workflow, "gh_api", return_value={"permission": "read"})
    @patch.dict(os.environ, {"GITHUB_EVENT_NAME": "issue_comment"})
    def test_read_only_collaborator_cannot_run_edits(self, api, codex):
        with self.assertRaises(ValueError):
            workflow.interactive(self.event(), "org/repo")
        codex.assert_not_called()

    @patch.object(workflow, "gh_api")
    @patch.object(workflow, "command")
    @patch.object(workflow, "git", return_value="abc")
    @patch.object(workflow, "run_codex")
    def test_review_posts_comments_for_the_reviewed_commit(self, codex, git, command, api):
        pr = {"head": {"repo": {"full_name": "org/repo"}, "sha": "abc"},
              "state": "open", "draft": False, "title": "change", "body": ""}
        api.return_value = pr
        command.return_value.stdout = "diff --git a/a.py b/a.py\n+++ b/a.py\n@@ -0,0 +1 @@\n+bad\n"
        codex.return_value = {"summary": "One bug", "findings": [
            {"title": "Bug", "body": "Explanation", "path": "a.py", "line": 1, "priority": 2}]}
        workflow.review({"pull_request": {"number": 7, "head": {"sha": "abc"}}}, "org/repo")
        endpoint, payload = api.call_args.args
        self.assertEqual(endpoint, "repos/org/repo/pulls/7/reviews")
        self.assertEqual(payload["commit_id"], "abc")
        self.assertEqual(payload["comments"][0]["line"], 1)

    @patch.object(workflow, "gh_api")
    @patch.object(workflow, "command")
    @patch.object(workflow, "git", return_value="abc")
    @patch.object(workflow, "run_codex", return_value={"summary": "OK", "findings": []})
    def test_updated_pr_does_not_receive_stale_review(self, codex, git, command, api):
        pr = {"head": {"repo": {"full_name": "org/repo"}, "sha": "abc"},
              "state": "open", "draft": False, "title": "change", "body": ""}
        api.side_effect = [pr, {**pr, "head": {**pr["head"], "sha": "new"}}]
        command.return_value.stdout = "diff"
        workflow.review({"pull_request": {"number": 7, "head": {"sha": "abc"}}}, "org/repo")
        self.assertEqual(api.call_count, 2)

    @patch.object(workflow, "command")
    @patch.dict(os.environ, {"GH_TOKEN": "secret-gh", "GITHUB_TOKEN": "secret-github", "CODEX_MODEL": ""})
    def test_codex_receives_prompt_on_stdin_and_no_github_token(self, command):
        def complete(args, **kwargs):
            self.assertEqual(args[-1], "-")
            self.assertEqual(kwargs["input"], "untrusted $(shell) prompt")
            self.assertNotIn("GH_TOKEN", kwargs["env"])
            self.assertNotIn("GITHUB_TOKEN", kwargs["env"])
            output = Path(args[args.index("--output-last-message") + 1])
            output.write_text('{"summary":"ok","findings":[]}')
        command.side_effect = complete
        self.assertEqual(workflow.run_codex("untrusted $(shell) prompt", schema=workflow.REVIEW_SCHEMA)["summary"], "ok")

    @patch.object(workflow, "command", side_effect=subprocess.CalledProcessError(1, ["codex"]))
    def test_codex_failure_is_not_treated_as_success(self, command):
        with self.assertRaises(subprocess.CalledProcessError):
            workflow.run_codex("prompt")

    def test_interactive_edits_are_committed_and_pushed_to_pr_branch(self):
        old_directory = Path.cwd()
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory) / "work"
            remote = Path(directory) / "remote.git"
            workspace.mkdir()
            subprocess.run(["git", "init", "--bare", "-q", str(remote)], check=True)
            os.chdir(workspace)
            try:
                workflow.git("init", "-q", "--initial-branch=main")
                Path("code.txt").write_text("before")
                workflow.git("add", "code.txt")
                workflow.git("-c", "user.name=test", "-c", "user.email=test@example.com",
                             "commit", "-qm", "initial")
                sha = workflow.git("rev-parse", "HEAD")
                workflow.git("push", str(remote), "HEAD:refs/heads/feature")
                pr = {"head": {"repo": {"full_name": "org/repo"}, "sha": sha, "ref": "feature"},
                      "base": {"ref": "main"}, "state": "open", "draft": False}
                posts = []

                def api(endpoint, payload=None):
                    if endpoint.endswith("/permission"):
                        return {"permission": "write"}
                    if endpoint == "repos/org/repo":
                        return {"default_branch": "main"}
                    if "/pulls/" in endpoint:
                        return pr
                    if endpoint.endswith("comments?per_page=100"):
                        return []
                    if payload:
                        posts.append(payload)
                        return {}
                    return {"title": "Fix", "body": "Fix code"}

                def codex(*args, **kwargs):
                    Path("code.txt").write_text("after")
                    Path(".codex").mkdir()
                    Path(".codex/memory.md").write_text("local memory")
                    return "Implemented and verified"

                def authenticated(*args):
                    if args[0] == "fetch":
                        return workflow.git("fetch", str(remote), "refs/heads/feature")
                    return workflow.git("push", str(remote), args[-1])

                event = self.event()
                event["issue"]["pull_request"] = {}
                with patch.object(workflow, "gh_api", side_effect=api), \
                     patch.object(workflow, "run_codex", side_effect=codex), \
                     patch.object(workflow, "authenticated_git", side_effect=authenticated), \
                     patch.dict(os.environ, {"GITHUB_EVENT_NAME": "issue_comment", "GITHUB_RUN_ID": "123"}):
                    workflow.interactive(event, "org/repo")
                self.assertEqual(workflow.git("rev-parse", "main"), sha)
                self.assertNotEqual(workflow.git("rev-parse", "HEAD"), sha)
                self.assertEqual(workflow.git("--git-dir", str(remote), "show", "feature:code.txt"), "after")
                self.assertEqual(workflow.git("ls-tree", "--name-only", "HEAD"), "code.txt")
                self.assertIn("Implemented", posts[0]["body"])
            finally:
                os.chdir(old_directory)

    def test_issue_saves_branch_and_compare_link_when_pr_creation_is_blocked(self):
        old_directory = Path.cwd()
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory) / "work"
            remote = Path(directory) / "remote.git"
            workspace.mkdir()
            subprocess.run(["git", "init", "--bare", "-q", str(remote)], check=True)
            os.chdir(workspace)
            try:
                workflow.git("init", "-q", "--initial-branch=main")
                Path("code.txt").write_text("before")
                workflow.git("add", "code.txt")
                workflow.git("-c", "user.name=test", "-c", "user.email=test@example.com",
                             "commit", "-qm", "initial")
                sha = workflow.git("rev-parse", "HEAD")
                workflow.git("push", str(remote), "HEAD:refs/heads/feature")
                pr = {"head": {"repo": {"full_name": "org/repo"}, "sha": sha, "ref": "feature"},
                      "base": {"ref": "main"}, "state": "open", "draft": False}
                posts = []

                def api(endpoint, payload=None):
                    if endpoint.endswith("/permission"):
                        return {"permission": "write"}
                    if endpoint == "repos/org/repo":
                        return {"default_branch": "main"}
                    if "/pulls/" in endpoint:
                        return pr
                    if endpoint.endswith("comments?per_page=100"):
                        return []
                    if payload:
                        posts.append(payload)
                        return {}
                    return {"title": "Fix", "body": "Fix code"}

                def codex(*args, **kwargs):
                    Path("code.txt").write_text("after")
                    Path(".codex").mkdir()
                    Path(".codex/memory.md").write_text("local memory")
                    return "Implemented and verified"

                def authenticated(*args):
                    if args[0] == "fetch":
                        return workflow.git("fetch", str(remote), "refs/heads/feature")
                    return workflow.git("push", str(remote), args[-1])

                event = self.event()
                dispatches = []
                original_command = workflow.command

                def run(args, **kwargs):
                    if args[:3] == ["gh", "workflow", "run"]:
                        dispatches.append(args)
                        return subprocess.CompletedProcess(args, 0, stdout="")
                    if args[:3] == ["gh", "pr", "create"]:
                        raise subprocess.CalledProcessError(1, args, stderr="GitHub Actions is not permitted to create or approve pull requests")
                    return original_command(args, **kwargs)
                with patch.object(workflow, "gh_api", side_effect=api), \
                     patch.object(workflow, "run_codex", side_effect=codex), \
                     patch.object(workflow, "authenticated_git", side_effect=authenticated), \
                     patch.object(workflow, "command", side_effect=run), \
                     patch.dict(os.environ, {"GITHUB_EVENT_NAME": "issue_comment", "GITHUB_RUN_ID": "123", "CODEX_CI_WORKFLOW": "tests.yml"}):
                    workflow.interactive(event, "org/repo")
                self.assertEqual(workflow.git("rev-parse", "main"), sha)
                self.assertNotEqual(workflow.git("rev-parse", "HEAD"), sha)
                self.assertEqual(workflow.git("--git-dir", str(remote), "show", "codex/issue-7-123:code.txt"), "after")
                self.assertEqual(workflow.git("ls-tree", "--name-only", "HEAD"), "code.txt")
                self.assertEqual(dispatches, [["gh", "workflow", "run", "tests.yml",
                                               "--repo", "org/repo", "--ref", "codex/issue-7-123"]])
                self.assertIn("Implemented", posts[0]["body"])
                self.assertIn("Создать PR вручную", posts[0]["body"])
                self.assertIn("codex%2Fissue-7-123?expand=1", posts[0]["body"])
            finally:
                os.chdir(old_directory)

    @patch.object(doctor, "run_codex")
    @patch.object(doctor, "command")
    @patch.object(doctor, "gh_api", return_value={"head_repository": {"full_name": "org/repo"}})
    @patch.dict(os.environ, {"WORKFLOW_NAME": "Codex Code", "WORKFLOW_STATUS": "failure"})
    def test_failed_job_cannot_be_reported_as_healthy(self, api, command, codex):
        command.return_value.stdout = "error log"
        codex.return_value = {"has_problems": False, "severity": "info", "summary": "ok", "problems": []}
        self.assertTrue(doctor.diagnose("org/repo", "123")["has_problems"])

    @patch.object(doctor, "run_codex")
    @patch.object(doctor, "command")
    @patch.object(doctor, "gh_api", return_value={"head_repository": {"full_name": "org/repo"}})
    def test_missing_logs_fail_diagnosis(self, api, command, codex):
        command.return_value.stdout = ""
        with self.assertRaises(ValueError):
            doctor.diagnose("org/repo", "123")
        codex.assert_not_called()

    def test_doctor_failure_produces_actionable_report(self):
        result = doctor.fallback("Authentication failed")
        self.assertTrue(result["has_problems"])
        self.assertIn("Authentication failed", result["problems"][0]["description"])


if __name__ == "__main__":
    unittest.main()
