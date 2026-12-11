"""Human-readable reports for Shifty validation results."""

from dataclasses import dataclass

import shifty
from rdflib import Graph, URIRef


@dataclass(frozen=True)
class ValidationReport:
    conforms: bool
    text: str


def validate(
    data: Graph,
    shapes: Graph,
    *,
    name: str,
    shape_name: str,
    verbose: bool = False,
    flex_components: int | None = None,
) -> ValidationReport:
    """Validate Turtle data and explain findings at the Violation threshold."""
    # Keep Info and Warning findings in the report and use Violation for the exit status.
    result = shifty.validate_algebra(data, shapes, minimum_severity="violation")
    status = "conforms" if result.conforms else "does not conform"
    lines = []
    if flex_components is not None:
        lines.append(f"FlexPSE components selected: {flex_components}.")
        if flex_components == 0:
            lines.append("Add flex:model annotations to check FlexPSE configuration.")
    lines.append(f"{name} {status} against {shape_name}.")
    if not result.violations:
        lines.append("No SHACL findings.")
    for finding in result.violations:
        focus = str(finding.focus_node)
        if focus.startswith("<") and focus.endswith(">"):
            # Use the input file's prefixes so readers can find the node in their Turtle.
            focus = URIRef(focus[1:-1]).n3(data.namespace_manager)
        shape = f" · {finding.shape_name}" if finding.shape_name else ""
        lines.append(f"\n[{finding.severity}] {focus}{shape}")
        for reason in finding.reasons:
            message = reason.author_message or reason.message
            lines.append(f"  {message}")
            if reason.message != message and (verbose or reason.path):
                lines.append(f"  Detail: {reason.message}")
            if verbose:
                if reason.path:
                    lines.append(f"  Path: {reason.path}")
                lines.append(f"  Constraint: {reason.constraint.render}")
                if reason.value is not None and reason.value != finding.focus_node:
                    lines.append(f"  Value: {reason.value}")
    for diagnostic in result.diagnostics:
        lines.append(f"\nDiagnostic: {diagnostic}")
    return ValidationReport(result.conforms, "\n".join(lines) + "\n")
