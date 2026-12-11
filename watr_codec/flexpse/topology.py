"""Recover directed equipment and port pairs from ASHRAE 223 data."""

from dataclasses import dataclass

import shifty
from rdflib import RDF, Graph, Namespace, URIRef
from rdflib.term import Identifier

from .workspace import Workspace, default_profile

S223 = Namespace("http://data.ashrae.org/standard223#")


@dataclass(frozen=True)
class Connection:
    iri: Identifier
    source: URIRef
    destination: URIRef
    outlet: Identifier | None
    inlet: Identifier | None


def infer_topology(data: Graph, workspace: Workspace) -> None:
    """Materialize connection statements in the in-memory model graph."""
    if default_profile(data) == "watr":
        rules = workspace.shapes("watr")
    elif (None, RDF.type, S223.Connection) in data or any(
        (None, predicate, None) in data
        for predicate in (S223.cnx, S223.connectsAt, S223.connectsThrough)
    ):
        rules = workspace.standard223_shapes()
    else:
        return
    # The 223 rules turn cnx and port ownership into connectsAt, connectsFrom, and connectsTo.
    shifty.infer(data, rules, in_place=True)


def _endpoint(data, ports, equipment, direction):
    owned = set(data.objects(equipment, S223.hasConnectionPoint))
    owned.update(data.subjects(S223.isConnectionPointOf, equipment))
    matches = ports & owned
    directed = {port for port in matches if (port, RDF.type, direction) in data}
    # connectsFrom/To can supply the direction for a uniquely owned port.
    candidates = directed or matches
    return next(iter(candidates)) if len(candidates) == 1 else None


def connections223(data: Graph) -> tuple[list[Connection], list[Identifier]]:
    """Return directed connections and any connections that need direction review."""
    directed, unresolved = [], []
    nodes = set(data.subjects(RDF.type, S223.Connection))
    nodes.update(data.subjects(S223.connectsFrom))
    nodes.update(data.subjects(S223.connectsTo))
    for node in sorted(nodes):
        ports = set(data.objects(node, S223.connectsAt))
        sources = set(data.objects(node, S223.connectsFrom))
        destinations = set(data.objects(node, S223.connectsTo))
        # A FlexPSE unit can declare port ownership without also being typed as 223 equipment.
        # In that case the 223 rules may leave the inverse ownership and endpoint links unset.
        for direction, owners in (
            (S223.OutletConnectionPoint, sources),
            (S223.InletConnectionPoint, destinations),
        ):
            if not owners:
                for port in ports:
                    if (port, RDF.type, direction) in data:
                        owners.update(data.objects(port, S223.isConnectionPointOf))
                        owners.update(data.subjects(S223.hasConnectionPoint, port))
        if len(sources) != 1 or len(destinations) != 1:
            unresolved.append(node)
            continue
        source, destination = next(iter(sources)), next(iter(destinations))
        if not isinstance(source, URIRef) or not isinstance(destination, URIRef):
            unresolved.append(node)
            continue
        directed.append(
            Connection(
                node,
                source,
                destination,
                _endpoint(data, ports, source, S223.OutletConnectionPoint),
                _endpoint(data, ports, destination, S223.InletConnectionPoint),
            )
        )
    return directed, unresolved
