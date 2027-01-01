"""Package-native assertions for the vendored Claude publishing assets."""

from __future__ import annotations

import json
import subprocess
import unittest
from pathlib import Path

from sc_compose_render import RenderFailed, render_text


PACKAGE_ROOT = next(path for path in Path(__file__).resolve().parents if (path / "install.py").is_file())
AGENTS = PACKAGE_ROOT / ".claude" / "agents"
PUBLISHING = PACKAGE_ROOT / ".claude" / "skills" / "publishing"


class PublishingAssetTests(unittest.TestCase):
    def test_channel_agents_are_background_workers_at_the_current_package_version(self) -> None:
        for name in (
            "crates-io-publisher",
            "github-release-publisher",
            "pypi-publisher",
            "npm-publisher",
            "homebrew-publisher",
            "scoop-publisher",
            "winget-publisher",
        ):
            text = (AGENTS / f"{name}.md").read_text(encoding="utf-8")
            self.assertIn("version: 0.1.0", text)
            self.assertIn("spawn_policy: background_agent_required", text)
            self.assertIn("publisher-channel-protocol.md", text)

    def test_publisher_is_the_only_named_orchestrator(self) -> None:
        text = (AGENTS / "publisher.md").read_text(encoding="utf-8")
        self.assertIn("version: 1.6.6", text)
        self.assertIn("spawn_policy: named_teammate_required", text)
        self.assertIn("role-specific background workers", text)
        self.assertIn("Never ask whether a token exists", text)

    def test_publish_agent_is_a_role_and_not_a_required_teammate_name(self) -> None:
        role = " ".join((AGENTS / "publisher.md").read_text(encoding="utf-8").split())
        skill = " ".join((PUBLISHING / "SKILL.md").read_text(encoding="utf-8").split())
        for text in (role, skill):
            self.assertIn("the publish agent (the teammate assigned the role in", text)
            self.assertIn("exactly one production publish agent", text)
            self.assertIn("named, full ATM teammate", text)
            self.assertIn("Do not use an unnamed background agent", text)
        self.assertIn("release-specific identity such as `<publish-agent>-<version>`", role)
        self.assertIn("cannot be mistaken for the production publish agent", role)
        self.assertIn("do not create version-specific production identities", skill)
        self.assertIn("rmux claude <publish-agent> --team <team-name>", skill)
        self.assertIn("rmux codex <publish-agent> --team <team-name>", skill)
        self.assertIn("`ATM_IDENTITY=<publish-agent>`", skill)
        self.assertIn(
            "If the team has not said who holds the role, a teammate named `publisher` holds it; "
            "otherwise ask the coordinator.",
            skill,
        )

        # Source only: a consumer's own documents are never checked.
        if not (PACKAGE_ROOT / ".sc-publish-source-root").is_file():
            return
        documents = [
            AGENTS / "publisher.md",
            AGENTS / "publisher-channel-protocol.md",
            PACKAGE_ROOT / ".cursor" / "agents" / "publisher.md",
            PACKAGE_ROOT / ".cursor" / "commands" / "cursor-publish.md",
            PACKAGE_ROOT / ".cursor" / "skills" / "cursor-publish" / "SKILL.md",
            PACKAGE_ROOT / "README.md",
            PACKAGE_ROOT / "docs" / "getting-started.md",
            *(path for path in PUBLISHING.rglob("*") if path.suffix in {".md", ".j2", ".yaml"}),
        ]
        for document in documents:
            text = " ".join(document.read_text(encoding="utf-8").split())
            with self.subTest(document=document.relative_to(PACKAGE_ROOT)):
                self.assertNotRegex(
                    text,
                    r"identity is exactly|ATM_IDENTITY=publisher|rmux \w+ publisher\b"
                    r"|(?<!teammate )named `?publisher|ATM `publisher`|production `publisher`|Agent name:",
                )

    def test_run_by_agent_asserts_the_publisher_role(self) -> None:
        import yaml

        for name, job in (
            ("release-candidate.yml", "establish-provenance"),
            ("release-preflight.yml", "preflight"),
        ):
            path = PACKAGE_ROOT / ".github" / "workflows" / name
            # BaseLoader keeps the `on` key a string.
            workflow = yaml.load(path.read_text(encoding="utf-8"), Loader=yaml.BaseLoader)
            field = workflow["on"]["workflow_dispatch"]["inputs"]["run_by_agent"]
            self.assertEqual(field["default"], "publisher")
            self.assertIn("Role assertion, not an agent name", field["description"])
            step = next(
                step
                for step in workflow["jobs"][job]["steps"]
                if step.get("name") == "Enforce publisher ownership input"
            )
            for value, accepted in (("publisher", True), ("someone-else", False)):
                with self.subTest(workflow=name, value=value):
                    script = step["run"].replace("${{ github.event.inputs.run_by_agent }}", value)
                    result = subprocess.run(
                        ["bash", "-c", script], capture_output=True, text=True, check=False
                    )
                    self.assertEqual(result.returncode == 0, accepted, result.stderr)
                    if not accepted:
                        self.assertIn("agent assigned the publisher role", result.stderr)
                        self.assertIn("run_by_agent=publisher whatever that agent is named", result.stderr)

    def test_release_candidate_workflow_and_shared_policy_require_provenance(self) -> None:
        workflow = (PACKAGE_ROOT / ".github" / "workflows" / "release-candidate.yml").read_text(
            encoding="utf-8"
        )
        gate = (PACKAGE_ROOT / ".github" / "scripts" / "release_gate.sh").read_text(
            encoding="utf-8"
        )
        policy = (PUBLISHING / "ref" / "release-state-strategy.md").read_text(encoding="utf-8")
        self.assertIn("tag -a \"${candidate_tag}\" origin/develop", workflow)
        self.assertIn("-c user.name=\"github-actions[bot]\"", workflow)
        self.assertIn(
            "-c user.email=\"41898282+github-actions[bot]@users.noreply.github.com\"",
            workflow,
        )
        self.assertIn("git merge-base --is-ancestor \"${candidate_tag}\" origin/develop", workflow)
        self.assertIn("release-candidate-v", gate)
        self.assertIn("git merge-base --is-ancestor \"$RELEASE_CANDIDATE_TAG\" \"$RELEASE_REF\"", gate)
        self.assertNotIn("git diff --quiet \"$MAIN_REF\" \"$DEVELOP_REF\"", gate)
        self.assertIn("Candidate Cut and Post-Cut Drift", policy)
        self.assertIn("do not delay the\nrelease", policy)

    def test_task_templates_require_a_recipient(self) -> None:
        for name in ("preflight.xml.j2", "publish.xml.j2"):
            text = (PUBLISHING / name).read_text(encoding="utf-8")
            self.assertIn("version: 0.1.0", text)
            self.assertIn("- recipient", text)
            self.assertIn("<recipient>{{ recipient }}</recipient>", text)

    def test_shared_publishing_documents_use_the_packaged_release_artifacts_script(self) -> None:
        """Prompt commands must match the path the installer copies to consumers."""
        canonical_script = PACKAGE_ROOT / ".github" / "scripts" / "release_artifacts.py"
        self.assertTrue(canonical_script.is_file())
        canonical_gate = PACKAGE_ROOT / ".github" / "scripts" / "release_gate.sh"
        self.assertTrue(canonical_gate.is_file())

        shared_documents = (
            AGENTS / "publisher.md",
            PUBLISHING / "SKILL.md",
            PUBLISHING / "ref" / "channel-contracts.md",
            PACKAGE_ROOT / ".cursor" / "agents" / "publisher.md",
            PACKAGE_ROOT / ".cursor" / "commands" / "cursor-publish.md",
            PACKAGE_ROOT / ".cursor" / "skills" / "cursor-publish" / "SKILL.md",
        )
        for document in shared_documents:
            text = document.read_text(encoding="utf-8")
            self.assertIn(".github/scripts/release_artifacts.py", text, document)
            self.assertNotRegex(
                text,
                r"(?<!\.github/)scripts/release_artifacts\.py",
                document,
            )
            self.assertNotRegex(text, r"(?<!\.github/)scripts/release_gate\.sh", document)

    def test_mandatory_channel_templates_are_packaged(self) -> None:
        homebrew = PACKAGE_ROOT / "release" / "homebrew" / "formula.rb.j2"
        scoop = PACKAGE_ROOT / "release" / "scoop" / "manifest.json.j2"
        self.assertTrue(homebrew.is_file())
        self.assertTrue(scoop.is_file())
        self.assertIn("{{ formula_class }}", homebrew.read_text(encoding="utf-8"))
        self.assertIn("{{ windows_url | tojson }}", scoop.read_text(encoding="utf-8"))

    def test_scoop_template_declares_the_variables_its_caller_passes(self) -> None:
        try:
            import sc_compose  # noqa: F401
        except ModuleNotFoundError:
            self.skipTest("sc-compose bindings are not provisioned in this environment")
        # The keys scoop-publish.yml always writes to scoop-vars.json.
        caller = {
            "version": "1.2.3",
            "description": 'A "quoted" tool & more',
            "homepage": "https://example.com/?a=1&b=2",
            "license": "MIT",
            "windows_url": "https://example.com/x_1.2.3_win.zip",
            "windows_sha256": "abc123",
            "extract_dir": "x_1.2.3_win",
            "binary": "bin/x.exe",
        }

        def render(variables: dict[str, object]) -> str:
            return render_text(PACKAGE_ROOT, "release/scoop/manifest.json.j2", variables)

        for binary in ("bin/x.exe", ["bin/a.exe", "bin/b.exe"]):
            rendered = json.loads(render({**caller, "binary": binary}))
            self.assertEqual(rendered["description"], caller["description"])
            self.assertEqual(rendered["architecture"]["64bit"]["bin"], binary)
        for missing in caller:
            partial = {key: value for key, value in caller.items() if key != missing}
            with self.assertRaisesRegex(RenderFailed, f"missing required variable: {missing}"):
                render(partial)


if __name__ == "__main__":
    unittest.main()
