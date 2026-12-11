"""Own the shared ontology cache and locate the shape sets used by the workflow."""

from functools import cached_property
from pathlib import Path

from ontoenv import OntoEnv
from rdflib import OWL, Graph, URIRef

from .catalog import SHAPES_FILE, generate_shapes
from .qudt import QudtResolver

WATR_URL = "https://watermetadata.org/watr-0.3.rc2.ttl"
WATR_IRI = "https://watermetadata.org/ontology/0.3.rc2/watr"
SHAPE_DATA = Path(__file__).with_name("data")
WATR_IMPORTS = frozenset(
    URIRef(iri) for iri in ("https://watermetadata.org/ontology/watr", WATR_IRI, WATR_URL)
)


def default_profile(data: Graph) -> str:
    """Use the WaTr shape set when the input declares a recognized WaTr import."""
    return "watr" if WATR_IMPORTS.intersection(data.objects(None, OWL.imports)) else "flex"


class Workspace:
    """Load shapes and units using the OntoEnv cache in one project directory."""

    def __init__(self, root: str | Path = ".") -> None:
        self.root = Path(root).resolve()

    @property
    def flex_shapes_path(self) -> Path:
        override = self.root / SHAPES_FILE
        return override if override.is_file() else SHAPE_DATA / SHAPES_FILE

    @cached_property
    def qudt(self) -> QudtResolver:
        # QudtResolver copies and indexes the vocabulary graphs for unit conversion.
        # The resolver stays usable after this connection releases the cache lock.
        with OntoEnv.connect(self.root) as env:
            return QudtResolver(env)

    def shapes(self, profile: str = "flex", *, path: str | Path | None = None) -> Graph:
        """Return a fresh graph for a named shape set or a user-supplied file."""
        if path is not None:
            return Graph().parse(path, format="turtle")
        if profile == "watr":
            return self._watr_shapes()
        if profile != "flex":
            raise ValueError(f"Unknown shape set {profile!r}. Use flex or watr.")
        return Graph().parse(self.flex_shapes_path, format="turtle")

    def generate_shapes(self, path: str | Path) -> None:
        """Regenerate the FlexPSE catalog at a known output path."""
        path = Path(path)
        graph = generate_shapes(qudt=self.qudt)
        path.parent.mkdir(parents=True, exist_ok=True)
        graph.serialize(destination=path, format="turtle")

    def _add_standard223(self, env: OntoEnv) -> str:
        standard = self.root / "223.ttl"
        if not standard.is_file():
            standard = SHAPE_DATA / "223.ttl"
        return env.add_no_imports(str(standard), overwrite=True)

    def standard223_shapes(self) -> Graph:
        """Load the local ASHRAE 223 graph and its connection inference rules."""
        with OntoEnv.connect(self.root) as env:
            return env.copy_graph(self._add_standard223(env))

    def _watr_shapes(self) -> Graph:
        with OntoEnv.connect(self.root) as env:
            # Refresh the local 223 graph and fetch the pinned WaTr release on a cache miss.
            s223 = self._add_standard223(env)
            if WATR_IRI not in env:
                env.add_no_imports(WATR_URL)
            vocabularies = []
            # The 223 property shapes need the QUDT class declarations for units and quantity kinds.
            for iri in env.get_ontology(WATR_IRI).imports:
                if iri.startswith("http://qudt.org/") and iri.endswith(
                    ("/vocab/unit", "/vocab/quantitykind")
                ):
                    if iri not in env:
                        iri = env.add_no_imports(iri.replace("http://", "https://", 1))
                    vocabularies.append(iri)
            # copy_union supplies the shapes and their vocabulary as a regular RDFLib graph.
            shapes, _ = env.copy_union([WATR_IRI, s223, *vocabularies], root=WATR_IRI)
        return shapes


def write_output(path: Path, text: str) -> None:
    """Write an output file and preserve an existing file at that path."""
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        with path.open("x", encoding="utf-8") as output:
            output.write(text)
    except FileExistsError:
        raise FileExistsError(f"{path} already exists. Choose a new output path.") from None
