"""Command-line workflow for validating, repairing, and building Turtle models."""

from argparse import SUPPRESS, ArgumentParser
from pathlib import Path

from flexcore.exceptions import FlexConfigError
from rdflib.exceptions import UniquenessError

from ._rdf import load_model
from .builder import build_model_from_rdf, export_model
from .catalog import SHAPES_FILE, target_models
from .defaults import apply_model_defaults
from .repair_options import RepairReview
from .scaffold import scaffold_model
from .validation import validate
from .workspace import Workspace, default_profile, write_output

PROFILES = {"flex": "FlexPSE shapes", "watr": "WaTr 0.3.rc2 + ASHRAE 223"}
PUMP_EXAMPLE = Path("examples/flexpse/pump/pump.ttl")
WATR_EXAMPLE = Path("examples/flexpse/pump-tank-battery/plant.ttl")


def _model_shapes(args, workspace, data):
    """Load the same shape sets for validation and repair."""
    shapes = workspace.shapes("flex")
    labels = [PROFILES["flex"]]
    if (args.profile or default_profile(data)) == "watr":
        shapes = shapes + workspace.shapes("watr")
        labels.append(PROFILES["watr"])
    if args.shapes is not None and args.shapes.resolve() != workspace.flex_shapes_path:
        shapes = shapes + workspace.shapes(path=args.shapes)
        labels.append(str(args.shapes))
    return shapes, " + ".join(labels)


def _validate(args, workspace):
    example = WATR_EXAMPLE if args.profile == "watr" else PUMP_EXAMPLE
    path = args.data or workspace.root / example
    data = load_model(path, args.annotations)
    shapes, label = _model_shapes(args, workspace, data)

    # The same selections drive validation and building. A WaTr-only dataset can
    # legitimately have zero selected units, so report FlexPSE coverage separately.
    selected = target_models(data, shapes)
    defaults = apply_model_defaults(data, shapes)
    if defaults:
        print(f"Applied {defaults} FlexPSE defaults for validation.")
    report = validate(
        data,
        shapes,
        name=path.name,
        shape_name=label,
        verbose=args.verbose,
        flex_components=len(selected),
    )
    print(report.text, end="")
    if args.output is not None:
        write_output(args.output, report.text)
        print(f"Wrote validation report to {args.output}.")
    return 0 if report.conforms else 1


def _show_repairs(review, data, *, verbose=False):
    for note in [*review.diagnostics, *review.notes]:
        print(note)
    for number, option in enumerate(review.options, start=1):
        print(f"\n{number}. Repair {option.focus} ({option.remaining} findings would remain)")
        for description, triples in option.changes:
            print(f"   {description}")
            if verbose:
                _show_triples(triples, data.namespace_manager, "+", indent="   ")


def _show_triples(triples, ns, sign, *, indent):
    for triple in triples:
        print(indent + sign + " " + " ".join(term.n3(ns) for term in triple) + " .")


def _choose_field(review, field, choices):
    if choices:
        prompt = "Option number or your own value (m to force manual entry)"
    else:
        prompt = f"Enter {review.input_hint(field)}"
    while True:
        try:
            answer = input(f"      {prompt}, Enter to skip, q to finish. ").strip()
            if answer.lower() == "q":
                return "finish"
            if not answer:
                return "skip"
            number = int(answer) if answer.isascii() and answer.isdecimal() else 0
            if 1 <= number <= len(choices):
                triples = choices[number - 1][1]
            else:
                if answer.lower() == "m":
                    answer = input(f"      Enter {review.input_hint(field)}. ").strip()
                    if not answer:
                        continue
                triples = review.manual(field, answer)
            review.stage(field, triples)
        except EOFError:
            return "finish"
        except (SyntaxError, TypeError, ValueError) as error:
            print(f"      {error}")
        else:
            print("      Accepted.")
            return "accepted"


def _review_fields(review, *, interactive, verbose):
    ns = review.graph.namespace_manager
    groups = {}
    for field in review.fields:
        value_node = field.node if field.existing is None else field.existing
        groups.setdefault(field.focus, {}).setdefault(value_node, []).append(field)
    for focus, node, shape, path in review.notes:
        groups.setdefault(focus, {}).setdefault(node, []).append((shape, path))

    accepted = 0
    for focus in sorted(groups):
        print(f"\nFocus node {focus.n3(ns)}")
        for node, fields in groups[focus].items():
            links = sorted({path.n3(ns) for path in review.graph.predicates(focus, node)})
            via = f" via {', '.join(links)}" if node != focus and links else ""
            print(f"  Value node {node.n3(ns)}{via}")
            for field in fields:
                if isinstance(field, tuple):
                    shape, path = field
                    label = f" ({shape.n3(ns)})" if shape else ""
                    print(f"    {path}{label} · No automatic patch suggested.")
                    continue
                label = f" ({field.shape.n3(ns)})" if field.shape else ""
                print(f"    {field.path.n3(ns)}{label} · {field.message}")
                description = review.description(field)
                if description:
                    print(f"      {description}")
                choices = review.choices(field)
                if not choices:
                    print("      No automatic patch suggested. Enter a value to repair this field.")
                if verbose:
                    _show_triples(field.deletions, ns, "-", indent="        ")
                for number, (description, triples) in enumerate(choices, start=1):
                    print(f"      {number}. {description}")
                    if verbose:
                        _show_triples(triples, ns, "+", indent="        ")
                if interactive:
                    result = _choose_field(review, field, choices)
                    if result == "finish":
                        return accepted
                    accepted += result == "accepted"
    return accepted


def _repair(args, workspace):
    data = load_model(args.data, args.annotations)
    shapes, _ = _model_shapes(args, workspace, data)
    target_models(data, shapes)
    defaults = apply_model_defaults(data, shapes)
    if defaults:
        print(f"Applied {defaults} FlexPSE defaults.")
    # Check each patch with the same SHACL inference used by validate.
    review = RepairReview(data, shapes, infer=True, bundled=args.choose is not None)
    if review.conforms:
        print("No repairs needed.")
        if not defaults or (args.output is None and args.choose is None):
            return 0
        repaired = review.graph
    elif args.choose is not None:
        _show_repairs(review, data, verbose=args.verbose)
        if not review.options:
            print("No candidate patch passed the SHACL repair check.")
            return 1
        repaired = review.apply(args.choose)
    else:
        for diagnostic in review.diagnostics:
            print(diagnostic)
        accepted = _review_fields(review, interactive=args.output is not None, verbose=args.verbose)
        if args.output is None:
            print("Use flex-shacl validate --verbose for constraint details.")
            if review.fields:
                print("Add --output FILE to choose repairs or enter values.")
            return 0
        if not accepted and not defaults:
            print("No edits selected.")
            return 0
        repaired = review.graph
    output = args.output or args.data.with_name(f"{args.data.stem}_repaired.ttl")
    write_output(output, repaired.serialize(format="turtle"))
    print(f"Wrote repaired Turtle to {output}.")
    if args.choose is None and review.remaining:
        print("Some SHACL findings remain. Run flex-shacl validate --verbose on the output.")
    return 0


def _build(args, workspace):
    output = args.output
    if output is None and not args.no_export:
        output = args.model.with_name(f"{args.model.stem}_model.json")
    if output is not None and output.suffix.lower() != ".json":
        raise ValueError("The model output must have a .json extension.")
    model = build_model_from_rdf(
        args.model, annotations=args.annotations, shapes_path=args.shapes, workspace=workspace
    )
    if output is not None:
        export_model(model, output)
    print(f"Built FlexPSE plant {model.name} with {model.time_block.n_points} time points.")
    if output is not None:
        print(f"Wrote FlexPSE JSON to {output}.")
    return 0


def _scaffold(args, workspace):
    output = args.output or args.model.with_name(f"{args.model.stem}_scaffold.py")
    if output.suffix.lower() != ".py":
        raise ValueError("The scaffold output must have a .py extension.")
    source = scaffold_model(
        args.model, workspace, annotations=args.annotations, shapes_path=args.shapes
    )
    write_output(output, source)
    print(f"Wrote editable FlexPSE Python to {output}.")
    return 0


def _shapes(args, workspace):
    output = args.output or workspace.root / SHAPES_FILE
    workspace.generate_shapes(output)
    print(f"Wrote FlexPSE SHACL shapes to {output}.")
    return 0


def main(argv=None):
    parser = ArgumentParser(
        description="Validate Turtle data, review repairs, and build FlexPSE models.",
        epilog="New here? See the FlexPSE walkthrough in README.md.",
    )
    parser.add_argument(
        "--workspace",
        type=Path,
        default=Path.cwd(),
        help="project directory for default inputs and the OntoEnv cache",
    )
    commands = parser.add_subparsers(dest="command")
    validate_cmd = commands.add_parser("validate", help="report SHACL findings for a Turtle file")
    validate_cmd.add_argument("data", nargs="?", type=Path, help="Turtle data file")
    validate_cmd.add_argument("--output", type=Path, help="also save the report as text")
    validate_cmd.set_defaults(run=_validate)

    repair_cmd = commands.add_parser("repair", help="review and edit Turtle values that fail SHACL")
    repair_cmd.add_argument("data", type=Path, help="Turtle data file")
    repair_cmd.add_argument(
        "--choose", type=int, metavar="NUMBER", help="save a numbered bundle"
    )
    repair_cmd.add_argument("--output", type=Path, help="choose edits and save them to a Turtle file")
    repair_cmd.set_defaults(run=_repair)

    build_cmd = commands.add_parser("build", help="build a FlexPSE plant and export JSON")
    build_cmd.add_argument("model", type=Path, help="annotated Turtle model")
    build_cmd.add_argument(
        "--output",
        "--export",
        type=Path,
        metavar="FILE.json",
        help="FlexPSE JSON output (default MODEL_model.json)",
    )
    build_cmd.add_argument("--no-export", action="store_true", help=SUPPRESS)
    build_cmd.set_defaults(run=_build)

    scaffold_cmd = commands.add_parser("scaffold", help="write an editable FlexPSE Python model")
    scaffold_cmd.add_argument("model", type=Path, help="Turtle model or plant description")
    scaffold_cmd.add_argument(
        "--output", type=Path, metavar="FILE.py", help="Python output (default MODEL_scaffold.py)"
    )
    scaffold_cmd.set_defaults(run=_scaffold)

    for command in (validate_cmd, repair_cmd, build_cmd, scaffold_cmd):
        command.add_argument("--annotations", type=Path, help="additional Turtle statements")
        command.add_argument(
            "--shapes",
            type=Path,
            help="explicit Turtle shapes file"
            if command in (build_cmd, scaffold_cmd)
            else "additional Turtle shapes file",
        )
    for command in (validate_cmd, repair_cmd):
        command.add_argument(
            "--profile",
            choices=PROFILES,
            help="use FlexPSE alone (flex) or include WaTr and ASHRAE 223 (watr)",
        )
        command.add_argument(
            "--verbose",
            action="store_true",
            help="show constraint details" if command is validate_cmd else "show patch triples",
        )

    shapes_cmd = commands.add_parser("shapes", help="regenerate the FlexPSE shape catalog")
    shapes_cmd.add_argument("--output", type=Path, help="destination (default flex_shapes.ttl)")
    shapes_cmd.set_defaults(run=_shapes)

    args = parser.parse_args(argv)
    if args.command is None:
        parser.print_help()
        return 0
    try:
        return args.run(args, Workspace(args.workspace))
    except (OSError, SyntaxError, ValueError, UniquenessError, FlexConfigError) as error:
        parser.exit(1, f"{error}\n")
