"""Load QUDT vocabularies with OntoEnv and convert quantity values."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ontoenv import OntoEnv
from pyomo.environ import units as pyunits
from rdflib import Graph, Namespace, RDF, RDFS, URIRef

if TYPE_CHECKING:
    from .shapes import FieldSpec

QUDT = Namespace("http://qudt.org/schema/qudt/")
UNIT = Namespace("http://qudt.org/vocab/unit/")
QK = Namespace("http://qudt.org/vocab/quantitykind/")
QKDV = Namespace("http://qudt.org/vocab/dimensionvector/")
QUDT_VOCABULARIES = (
    "http://qudt.org/3.2.1/vocab/unit",
    "http://qudt.org/3.2.1/vocab/quantitykind",
)


def _fmt_qudt_exp(val: float | int) -> str:
    f = float(val)
    return str(int(f)) if f.is_integer() else str(f).replace(".", "dot")


def _pint_dim_to_qudt_dimvec(pint_unit: Any) -> URIRef:
    """QUDT order: A(substance) E(current) L(length) I(luminosity) M(mass) H(temp) T(time) D(dimless)."""
    dims = pint_unit.dimensionality
    a = _fmt_qudt_exp(dims.get("[substance]", 0))
    e = _fmt_qudt_exp(dims.get("[current]", 0))
    l = _fmt_qudt_exp(dims.get("[length]", 0))
    i = _fmt_qudt_exp(dims.get("[luminosity]", 0))
    m = _fmt_qudt_exp(dims.get("[mass]", 0))
    h = _fmt_qudt_exp(dims.get("[temperature]", 0))
    t = _fmt_qudt_exp(dims.get("[time]", 0))
    # QUDT sets the D flag for a dimensionless vector.
    d = "1" if all(v == "0" for v in (a, e, l, i, m, h, t)) else "0"
    return QKDV[f"A{a}E{e}L{l}I{i}M{m}H{h}T{t}D{d}"]


def _pint_to_ucum_candidates(pint_unit: Any) -> list[str]:
    ucum_atom_map = {
        "hr": "h",
        "hour": "h",
        "sec": "s",
        "second": "s",
        "min": "min",
        "degC": "Cel",
        "kWh": "kW.h",
        "Wh": "W.h",
        "MWh": "MW.h",
    }

    num_parts: list[str] = []
    den_parts: list[str] = []
    for uname, exp in pint_unit._units.items():
        try:
            sym = f"{pyunits._pint_registry.Unit(uname):~}"
        except Exception:
            sym = uname
        sym = ucum_atom_map.get(sym, ucum_atom_map.get(uname, sym))
        abs_exp = abs(int(exp) if float(exp).is_integer() else exp)
        token = sym if abs_exp == 1 else f"{sym}{abs_exp}"
        (num_parts if exp > 0 else den_parts).append(token)

    candidates: list[str] = []
    num_str = ".".join(num_parts) if num_parts else "1"
    if den_parts:
        # Try both division and negative exponents, such as J/m3 and J.m-3.
        den_str = ".".join(den_parts)
        candidates.append(f"{num_str}/{den_str}")
        if len(den_parts) > 1:
            candidates.append(f"{num_str}/({den_str})")
        neg_parts = [
            f"{p[:-1]}-{p[-1]}" if p[-1].isdigit() else f"{p}-1"
            for p in den_parts
        ]
        candidates.append(".".join(num_parts + neg_parts))
    else:
        candidates.append(num_str)

    candidates.extend([f"{pint_unit:~}", f"{pint_unit:~P}"])
    return list(dict.fromkeys(candidates))


class QudtResolver:
    """Resolve Pyomo/Pint units to QUDT IRIs and convert between compatible QUDT units."""

    def __init__(
        self,
        env: OntoEnv,
        *,
        extensions: str | Path | Sequence[str | Path] = (),
    ) -> None:
        self._g = Graph()
        for iri in QUDT_VOCABULARIES:
            if iri not in env:
                # The resolver needs vocabulary data, which these two graphs contain.
                env.add(iri.replace("http://", "https://", 1), fetch_imports=False)
            # Copy the triples so the resolver can outlive the OntoEnv connection.
            self._g += env.get_graph(iri)

        if isinstance(extensions, (str, Path)):
            extensions = (extensions,)
        for source in extensions:
            location = str(source)
            if location.startswith(("https://", "http://")):
                graph_iri = location
            else:
                path = Path(source).resolve()
                location = str(path)
                graph_iri = path.as_uri()
            if graph_iri in QUDT_VOCABULARIES:
                continue
            # Store each extension by source so files can share an ontology declaration.
            iri = env.add(location, overwrite=True, fetch_imports=False, rename=graph_iri)
            self._g += env.get_graph(iri)

        self._by_ucum: dict[str, list[URIRef]] = {}
        self._by_symbol: dict[str, list[URIRef]] = {}
        self._units_by_qk: dict[URIRef, list[URIRef]] = {}
        self._qks_by_dimvec: dict[URIRef, list[URIRef]] = {}
        self._multiplier: dict[URIRef, float] = {}
        self._offset: dict[URIRef, float] = {}

        for s, o in self._g.subject_objects(QUDT.ucumCode):
            self._by_ucum.setdefault(str(o), []).append(s)
        for s, o in self._g.subject_objects(QUDT.symbol):
            self._by_symbol.setdefault(str(o), []).append(s)
        # QUDT links units and quantity kinds in both directions.
        for u, qk in self._g.subject_objects(QUDT.hasQuantityKind):
            self._units_by_qk.setdefault(qk, []).append(u)
        for qk, u in self._g.subject_objects(QUDT.applicableUnit):
            self._units_by_qk.setdefault(qk, []).append(u)
        for s, dv in self._g.subject_objects(QUDT.hasDimensionVector):
            if str(s).startswith(str(QK)) or (s, RDF.type, QUDT.QuantityKind) in self._g:
                self._qks_by_dimvec.setdefault(dv, []).append(s)
        for u, m in self._g.subject_objects(QUDT.conversionMultiplier):
            try:
                self._multiplier[u] = float(m)
            except (TypeError, ValueError):
                pass
        for u, off in self._g.subject_objects(QUDT.conversionOffset):
            try:
                self._offset[u] = float(off)
            except (TypeError, ValueError):
                pass

    def resolve(
        self, pyomo_unit: Any, field_name: str = ""
    ) -> tuple[URIRef | None, URIRef | None, list[URIRef]]:
        """Return (canonical_unit_iri, quantity_kind_iri, compatible_unit_iris)."""
        if pyomo_unit is None:
            return None, None, []

        try:
            pint_u = pyunits._pint_registry.Unit(str(pyomo_unit))
        except Exception:
            return None, None, []

        unit_iri = self._match_unit_iri(pint_u)
        qk_iri: URIRef | None = None

        if unit_iri == UNIT.UNITLESS:
            # Ratios let a field accept both fractions and percentages.
            qk_iri = QK.DimensionlessRatio
        elif unit_iri is not None:
            candidates = list(self._g.objects(unit_iri, QUDT.hasQuantityKind))
            qk_iri = self._disambiguate(candidates, field_name)

        dim_vec = _pint_dim_to_qudt_dimvec(pint_u)
        if qk_iri is None:
            # Infer the quantity kind from dimensions when no unit matches.
            qk_iri = self._disambiguate(self._qks_by_dimvec.get(dim_vec, []), field_name)

        # Keep units with matching dimensions and a usable conversion factor.
        compatible_units = sorted(
            {
                unit for unit in self._units_by_qk.get(qk_iri, [])
                if self._multiplier.get(unit, 0) > 0
                and (unit, QUDT.hasDimensionVector, dim_vec) in self._g
            },
            key=str,
        )
        if unit_iri is not None and unit_iri not in compatible_units:
            compatible_units.insert(0, unit_iri)

        return unit_iri, qk_iri, compatible_units

    def convert_value(
        self, value: float, from_unit: URIRef, to_unit: URIRef | None
    ) -> float:
        """Convert numeric value between QUDT units via QUDT conversionMultiplier/Offset."""
        if to_unit is None or from_unit == to_unit:
            return float(value)
        m_src = self._multiplier.get(from_unit)
        m_dst = self._multiplier.get(to_unit)
        if m_src is None or m_dst is None:
            raise ValueError(
                f"Missing qudt:conversionMultiplier for {from_unit} -> {to_unit}"
            )
        off_src = self._offset.get(from_unit, 0.0)
        off_dst = self._offset.get(to_unit, 0.0)
        # Apply the source offset before scaling to SI, then reverse the target conversion.
        si_val = (float(value) + off_src) * m_src
        return si_val / m_dst - off_dst

    def to_model_value(self, value: float, from_unit: URIRef, field: FieldSpec) -> float:
        if field.unit_iri is not None:
            return self.convert_value(value, from_unit, field.unit_iri)
        # Convert through SI when QUDT lacks the exact Pyomo unit.
        if from_unit not in field.compatible_units:
            raise ValueError(f"Cannot convert {from_unit} to {field.pyomo_unit} for {field.name}")
        registry = pyunits._pint_registry
        target = registry.Unit(str(field.pyomo_unit))
        base = registry.Quantity(1, target).to_base_units().units
        si_value = (value + self._offset.get(from_unit, 0)) * self._multiplier[from_unit]
        return registry.Quantity(si_value, base).to(target).magnitude

    def from_model_value(self, value: float, to_unit: URIRef, field: FieldSpec) -> float:
        # Express model bounds in the unit used by the RDF input.
        if field.unit_iri is not None:
            return self.convert_value(value, field.unit_iri, to_unit)
        registry = pyunits._pint_registry
        target = registry.Unit(str(field.pyomo_unit))
        si_value = registry.Quantity(value, target).to_base_units().magnitude
        return si_value / self._multiplier[to_unit] - self._offset.get(to_unit, 0)

    def _match_unit_iri(self, pint_u: Any) -> URIRef | None:
        if pint_u == pyunits._pint_registry.dimensionless:
            return UNIT.UNITLESS
        dim_vec = _pint_dim_to_qudt_dimvec(pint_u)
        for code in _pint_to_ucum_candidates(pint_u):
            for index in (self._by_ucum, self._by_symbol):
                hits = index.get(code, [])
                if not hits:
                    continue
                for h in sorted(hits, key=str):
                    # A matching code or symbol can still describe a different dimension.
                    if (h, QUDT.hasDimensionVector, dim_vec) in self._g:
                        return h
        return None

    def _disambiguate(
        self, candidates: list[URIRef], field_name: str
    ) -> URIRef | None:
        if not candidates:
            return None
        if len(candidates) == 1:
            return candidates[0]

        # Use the field name to distinguish kinds with the same dimensions.
        tokens = {tok for tok in field_name.lower().replace("-", "_").split("_") if tok}
        best_score = -1
        best_cand = candidates[0]
        for cand in sorted(candidates, key=lambda iri: (len(str(iri)), str(iri))):
            local_name = str(cand).rsplit("/", 1)[-1].lower()
            labels = " ".join(str(lbl).lower() for lbl in self._g.objects(cand, RDFS.label))
            haystack = f"{local_name} {labels}"
            score = sum(1 for tok in tokens if tok in haystack)
            if score > best_score:
                best_score = score
                best_cand = cand
        return best_cand
