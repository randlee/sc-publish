"""Render one template in tests with every sc-compose wheel the kit's floor accepts."""

from __future__ import annotations

from pathlib import Path


class RenderFailed(Exception):
    """sc-compose refused the render; the text is its message."""


def render_text(
    root: Path, template: str, variables: dict[str, object], *, strict: bool = True
) -> str:
    import sc_compose

    def checked(value):
        if isinstance(value, sc_compose.ScError):
            raise RenderFailed(value.message)
        return value

    composed = checked(
        sc_compose.compose_file(
            checked(
                sc_compose.ComposeRequest.create(
                    root=root,
                    mode=checked(sc_compose.ComposeMode.file(template)),
                    vars_input=variables,
                    policy=checked(
                        sc_compose.ComposePolicy.create(
                            strict_undeclared_variables=strict
                        )
                    ),
                )
            )
        )
    )
    return composed.rendered_text
