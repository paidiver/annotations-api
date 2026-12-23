"""Build EML dataset metadata for OBIS Darwin Core Archives."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from xml.etree import ElementTree as ET

from api.services.cached_worms_client import CachedWoRMSClient
from api.services.obis.export import ObisTables

EML_NS = "eml://ecoinformatics.org/eml-2.2.0"
XSI_NS = "http://www.w3.org/2001/XMLSchema-instance"
BODC_NAME = "British Oceanographic Data Centre (BODC)"
BODC_URL = "https://www.bodc.ac.uk/"
BODC_EMAIL = "enquiries@bodc.ac.uk"


def build_obis_eml(  # noqa: PLR0913
    tables: ObisTables,
    *,
    title: str,
    abstract: str | None = None,
    creators: list[dict[str, str]] | None = None,
    license_name: str | None = None,
    license_uri: str | None = None,
    citation: str | None = None,
    project_names: list[str] | None = None,
    funding: str | None = None,
    method_descriptions: list[str] | None = None,
) -> tuple[str, list[str]]:
    """Create an EML 2.2 document and metadata warnings for an export.

    Args:
        tables: The validated DwC-A table data used for coverage and taxonomy.
        title: Dataset title.
        abstract: Dataset abstract, if supplied by the source.
        creators: Creator dictionaries with ``name`` and optional ``uri``.
        license_name: Human-readable licence name.
        license_uri: Licence URI.
        citation: Dataset citation, when available.
        project_names: Distinct project names represented in this export.
        funding: Funding statement, if available.
        method_descriptions: Distinct sampling and processing method descriptions.

    Returns:
        EML XML and non-blocking metadata warnings.
    """
    warnings: list[str] = []
    if not citation:
        citation = (
            f"{title}. Dataset exported from the PAIDIVER Annotations API on {datetime.now(UTC).date().isoformat()}."
        )
        warnings.append("No source citation was supplied; a generated export citation was used.")
    if not abstract:
        count = len(tables["occurrence"])
        abstract = f"Dataset containing {count} marine image annotations exported from the PAIDIVER Annotations API."
        warnings.append("No dataset abstract was supplied; a short generated summary was used.")

    root = _create_eml_root()
    dataset = _create_dataset(root, title, abstract, citation, creators, warnings)
    _add_organizations_and_rights(dataset, license_name, license_uri)
    _add_project_and_methods(dataset, project_names, funding, method_descriptions)
    warnings.extend(_add_taxonomy(dataset, tables))
    return ET.tostring(root, encoding="unicode", xml_declaration=True), warnings


def _create_eml_root() -> ET.Element:
    """Create the EML root element with its document metadata."""
    ET.register_namespace("eml", EML_NS)
    ET.register_namespace("xsi", XSI_NS)
    return ET.Element(
        f"{{{EML_NS}}}eml",
        {
            "packageId": "paidiver-annotations-api:export",
            "system": "PAIDIVER Annotations API",
            "scope": "system",
            "{http://www.w3.org/XML/1998/namespace}lang": "en",
            f"{{{XSI_NS}}}schemaLocation": f"{EML_NS} https://eml.ecoinformatics.org/eml-2.2.0/eml.xsd",
        },
    )


def _create_dataset(  # noqa: PLR0913, PLR0917
    root: ET.Element,
    title: str,
    abstract: str,
    citation: str,
    creators: list[dict[str, str]],
    warnings: list[str],
) -> ET.Element:
    """Add core dataset metadata and return its EML element."""
    dataset = ET.SubElement(root, f"{{{EML_NS}}}dataset")
    ET.SubElement(dataset, f"{{{EML_NS}}}title").text = title
    creators = [creator for creator in (creators or []) if creator.get("name")]
    for creator in creators:
        _add_party(dataset, "creator", creator["name"], creator.get("uri"))
    if not creators:
        _add_party(dataset, "creator", BODC_NAME, BODC_URL)
        warnings.append(
            "No dataset creator was supplied; BODC is listed as the metadata provider and fallback creator."
        )
    _add_party(dataset, "metadataProvider", BODC_NAME, BODC_URL)
    ET.SubElement(dataset, f"{{{EML_NS}}}pubDate").text = datetime.now(UTC).date().isoformat()
    ET.SubElement(dataset, f"{{{EML_NS}}}language").text = "eng"
    abstract_node = ET.SubElement(dataset, f"{{{EML_NS}}}abstract")
    ET.SubElement(abstract_node, f"{{{EML_NS}}}para").text = abstract
    citation_node = ET.SubElement(dataset, f"{{{EML_NS}}}citation")
    ET.SubElement(citation_node, f"{{{EML_NS}}}para").text = citation
    contact = ET.SubElement(dataset, f"{{{EML_NS}}}contact")
    _add_organization(contact, BODC_NAME, BODC_URL, BODC_EMAIL)
    return dataset


def _add_organizations_and_rights(dataset: ET.Element, license_name: str | None, license_uri: str | None) -> None:
    """Add publisher and licence metadata."""
    publisher = ET.SubElement(dataset, f"{{{EML_NS}}}publisher")
    _add_organization(publisher, BODC_NAME, BODC_URL, BODC_EMAIL)
    if license_name or license_uri:
        rights = ET.SubElement(dataset, f"{{{EML_NS}}}intellectualRights")
        para = ET.SubElement(rights, f"{{{EML_NS}}}para")
        if license_uri:
            link = ET.SubElement(para, f"{{{EML_NS}}}ulink", {"url": license_uri})
            link.text = license_name or license_uri
        else:
            para.text = license_name


def _add_project_and_methods(
    dataset: ET.Element,
    project_names: list[str] | None,
    funding: str | None,
    method_descriptions: list[str] | None,
) -> None:
    """Add distinct project, funding, and method metadata."""
    project_names = sorted(set(filter(None, project_names or [])))
    if project_names or funding:
        project = ET.SubElement(dataset, f"{{{EML_NS}}}project")
        for name in project_names:
            ET.SubElement(project, f"{{{EML_NS}}}title").text = name
        if funding:
            funding_node = ET.SubElement(project, f"{{{EML_NS}}}funding")
            ET.SubElement(funding_node, f"{{{EML_NS}}}para").text = funding
    methods = sorted(set(filter(None, method_descriptions or [])))
    if methods:
        methods_node = ET.SubElement(dataset, f"{{{EML_NS}}}methods")
        for method in methods:
            method_node = ET.SubElement(methods_node, f"{{{EML_NS}}}methodStep")
            description = ET.SubElement(method_node, f"{{{EML_NS}}}description")
            ET.SubElement(description, f"{{{EML_NS}}}para").text = method


def _add_taxonomy(dataset: ET.Element, tables: ObisTables) -> list[str]:
    """Resolve distinct occurrence taxa and add their classification when available."""
    warnings: list[str] = []
    taxa = sorted(
        {
            int(row["scientificNameID"].rsplit(":", 1)[-1])
            for row in tables["occurrence"]
            if row.get("scientificNameID") and str(row["scientificNameID"]).rsplit(":", 1)[-1].isdigit()
        }
    )
    if taxa:
        try:
            classification = CachedWoRMSClient().bulk_classification(taxa)
            _add_taxonomic_coverage(dataset, classification)
        except Exception:
            warnings.append("WoRMS taxonomy lookup was unavailable; taxonomic coverage was omitted from EML.")
    return warnings


def _add_party(parent: ET.Element, tag: str, name: str, uri: str | None) -> None:
    """Add a creator or metadata provider to the EML dataset.

    Args:
        parent: The EML dataset element.
        tag: Either ``creator`` or ``metadataProvider``.
        name: The human-readable name of the party.
        uri: Optional URI for the party, e.g., ORCID or ROR.
    """
    party = ET.SubElement(parent, f"{{{EML_NS}}}{tag}")
    ET.SubElement(party, f"{{{EML_NS}}}organizationName").text = name
    if uri:
        user_id = ET.SubElement(party, f"{{{EML_NS}}}userId", {"directory": "URI"})
        user_id.text = uri


def _add_organization(parent: ET.Element, name: str, url: str, email: str) -> None:
    """Add an organization to the EML dataset.

    Args:
        parent: The EML dataset element.
        name: The human-readable name of the organization.
        url: The organization's website URL.
        email: The organization's contact email address.
    """
    ET.SubElement(parent, f"{{{EML_NS}}}organizationName").text = name
    address = ET.SubElement(parent, f"{{{EML_NS}}}address")
    ET.SubElement(address, f"{{{EML_NS}}}deliveryPoint").text = "Polaris House, North Star Avenue"
    ET.SubElement(address, f"{{{EML_NS}}}city").text = "Swindon"
    ET.SubElement(address, f"{{{EML_NS}}}postalCode").text = "SN2 1EU"
    ET.SubElement(address, f"{{{EML_NS}}}country").text = "United Kingdom"
    ET.SubElement(parent, f"{{{EML_NS}}}electronicMailAddress").text = email
    ET.SubElement(parent, f"{{{EML_NS}}}onlineUrl").text = url


def _add_taxonomic_coverage(dataset: ET.Element, classification: list[dict[str, Any]]) -> None:
    """Add taxonomic coverage to the EML dataset.

    Args:
        dataset: The EML dataset element.
        classification: List of taxonomic classification dictionaries from WoRMS.
    """
    if not classification:
        return
    coverage = ET.SubElement(dataset, f"{{{EML_NS}}}coverage")
    taxonomic = ET.SubElement(coverage, f"{{{EML_NS}}}taxonomicCoverage")
    ET.SubElement(taxonomic, f"{{{EML_NS}}}taxonomicClassification")
    first = taxonomic[-1]
    ET.SubElement(first, f"{{{EML_NS}}}taxonRankName").text = "Higher taxonomy represented"
    ET.SubElement(first, f"{{{EML_NS}}}taxonRankValue").text = ", ".join(
        sorted(
            {
                str(ancestor["scientific_name"])
                for item in classification
                for ancestor in item.get("classification", [])
                if ancestor.get("rank", "").lower() in {"class", "order", "family"}
            }
        )
    ) or ", ".join(sorted({str(x.get("scientific_name", "")) for x in classification}))
    for item in classification:
        node = ET.SubElement(taxonomic, f"{{{EML_NS}}}taxonomicClassification")
        ET.SubElement(node, f"{{{EML_NS}}}taxonRankName").text = str(item.get("rank") or "taxon")
        ET.SubElement(node, f"{{{EML_NS}}}taxonRankValue").text = str(item.get("scientific_name") or "")
        for ancestor in item.get("classification", []):
            ancestor_node = ET.SubElement(node, f"{{{EML_NS}}}taxonomicClassification")
            ET.SubElement(ancestor_node, f"{{{EML_NS}}}taxonRankName").text = str(
                ancestor.get("rank") or "higher taxon"
            )
            ET.SubElement(ancestor_node, f"{{{EML_NS}}}taxonRankValue").text = str(
                ancestor.get("scientific_name") or ""
            )
