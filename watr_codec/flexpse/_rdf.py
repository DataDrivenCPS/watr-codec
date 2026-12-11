"""Load the RDF sources accepted by Flex SHACL."""

from pathlib import Path

from rdflib import Graph

RdfSource = Graph | str | Path


def load_model(path: str | Path, annotations: str | Path | None = None) -> Graph:
    """Read a Turtle model and an optional file of additional statements."""
    graph = Graph().parse(path, format="turtle")
    if annotations is not None:
        graph.parse(annotations, format="turtle")
    return graph


def load_graph(source: RdfSource) -> Graph:
    """Return an rdflib graph from a graph, Turtle string, or Turtle file."""
    if isinstance(source, Graph):
        return source
    if isinstance(source, Path):
        return Graph().parse(source, format="turtle")
    if "\n" not in source:
        path = Path(source)
        try:
            is_file = path.is_file()
        except OSError:
            is_file = False
        if is_file:
            return Graph().parse(path, format="turtle")
    return Graph().parse(data=source, format="turtle")
