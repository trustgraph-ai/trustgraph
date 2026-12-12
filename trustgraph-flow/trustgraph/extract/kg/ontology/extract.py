"""
OntoRAG: Ontology-based knowledge extraction service.
Extracts ontology-conformant triples from text chunks.
"""

import json
import logging
import time
from typing import List, Dict, Any, Optional
from prometheus_client import Counter, Histogram

from .. extract_metrics import (
    extraction_duration_metric, extraction_triple_metric,
    extraction_empty_metric,
)

from .... schema import Triple, Term, IRI, LITERAL
from .... schema import EntityContext
from .... schema import OntologyRequest, OntologyResponse
from .... rdf import RDF_TYPE, RDF_LABEL, DEFINITION
from .... base import ExtractionServiceBase, RequestResponseSpec

from .ontology_selector import OntologySubset
from .text_processor import TextProcessor
from .simplified_parser import parse_extraction_response
from .triple_converter import TripleConverter

from .... flow_version import __version__ as COMPONENT_VERSION

logger = logging.getLogger(__name__)

default_ident = "kg-extract-ontology"

# URI prefix mappings for common namespaces
URI_PREFIXES = {
    "rdf:": "http://www.w3.org/1999/02/22-rdf-syntax-ns#",
    "rdfs:": "http://www.w3.org/2000/01/rdf-schema#",
    "owl:": "http://www.w3.org/2002/07/owl#",
    "skos:": "http://www.w3.org/2004/02/skos/core#",
    "schema:": "https://schema.org/",
    "xsd:": "http://www.w3.org/2001/XMLSchema#",
}


def make_term(v, is_uri):
    """Helper to create Term from value and is_uri flag."""
    if is_uri:
        return Term(type=IRI, iri=v)
    else:
        return Term(type=LITERAL, value=v)


class Processor(ExtractionServiceBase):

    def __init__(self, **params):

        super(Processor, self).__init__(
            **params | {
                "component_version": COMPONENT_VERSION,
            }
        )

        if not hasattr(__class__, "ontology_selection_count_metric"):
            from trustgraph.base.metrics import BUCKETS_STANDARD
            __class__.ontology_selection_count_metric = Histogram(
                'tg_ontology_selection_count',
                'Ontology elements selected per chunk',
                ["processor"],
                buckets=[0, 1, 2, 3, 5, 8, 10, 15, 20, 30, 50],
            )
            __class__.ontology_selection_duration_metric = Histogram(
                'tg_ontology_selection_duration_seconds',
                'Ontology service request time per chunk',
                ["processor"],
                buckets=BUCKETS_STANDARD,
            )
            __class__.ontology_no_match_metric = Counter(
                'tg_ontology_no_match_total',
                'Chunks with no ontology match',
                ["processor"],
            )

        self.register_specification(
            RequestResponseSpec(
                request_name="ontology-request",
                response_name="ontology-response",
                request_schema=OntologyRequest,
                response_schema=OntologyResponse,
            )
        )

        self.text_processor = TextProcessor()
        self.top_k = params.get("top_k", 10)
        self.similarity_threshold = params.get("similarity_threshold", 0.3)

    async def _select_ontology_subset(self, flow, chunk, ontology_ids=None):
        """Split chunk into segments, query ontology service per segment,
        and merge results into a single OntologySubset."""

        segments = self.text_processor.process_chunk(
            chunk, extract_phrases=True
        )
        logger.debug(f"Split chunk into {len(segments)} segments")

        merged_classes = {}
        merged_obj_props = {}
        merged_dt_props = {}
        ontology_id = ""

        for segment in segments:
            response = await flow("ontology-request").request(
                OntologyRequest(
                    operation="subset",
                    text=segment.text,
                    top_k=self.top_k,
                    similarity_threshold=self.similarity_threshold,
                    ontology_ids=ontology_ids or [],
                )
            )

            if response.error:
                logger.warning(
                    f"Ontology service error for segment "
                    f"'{segment.text[:60]}': {response.error.message}"
                )
                continue

            if not ontology_id and response.ontology_id:
                ontology_id = response.ontology_id

            for k, v in response.classes.items():
                if k not in merged_classes:
                    merged_classes[k] = json.loads(v) if isinstance(v, str) else v

            for k, v in response.object_properties.items():
                if k not in merged_obj_props:
                    merged_obj_props[k] = json.loads(v) if isinstance(v, str) else v

            for k, v in response.datatype_properties.items():
                if k not in merged_dt_props:
                    merged_dt_props[k] = json.loads(v) if isinstance(v, str) else v

        return OntologySubset(
            ontology_id=ontology_id,
            classes=merged_classes,
            object_properties=merged_obj_props,
            datatype_properties=merged_dt_props,
            metadata={},
            relevance_score=1.0,
        )

    async def do_extract(self, text, chunk_doc_id, flow, **kwargs):

        ontology_ids = kwargs.get("ontology_ids", [])

        logger.debug(f"Processing chunk: {text[:200]}...")

        t_sel = time.monotonic()
        ontology_subset = await self._select_ontology_subset(
            flow, text, ontology_ids=ontology_ids,
        )
        __class__.ontology_selection_duration_metric.labels(
            processor=self.id,
        ).observe(time.monotonic() - t_sel)

        if (
            not ontology_subset.classes
            and not ontology_subset.object_properties
            and not ontology_subset.datatype_properties
        ):
            logger.warning("No relevant ontology elements found for chunk")
            __class__.ontology_no_match_metric.labels(
                processor=self.id,
            ).inc()
            return [], [], []

        selected_count = (
            len(ontology_subset.classes)
            + len(ontology_subset.object_properties)
            + len(ontology_subset.datatype_properties)
        )
        __class__.ontology_selection_count_metric.labels(
            processor=self.id,
        ).observe(selected_count)

        logger.debug(
            f"Selected ontology subset with "
            f"{len(ontology_subset.classes)} classes, "
            f"{len(ontology_subset.object_properties)} object properties, "
            f"{len(ontology_subset.datatype_properties)} datatype properties"
        )

        prompt_variables = self.build_extraction_variables(
            text, ontology_subset
        )

        extracted_triples = await self.extract_with_simplified_format(
            flow, text, ontology_subset, prompt_variables
        )

        ontology_triples = self.build_ontology_triples(ontology_subset)

        content_triples = extracted_triples + ontology_triples

        entity_contexts = self.build_entity_contexts(content_triples)

        logger.info(
            f"Extracted {len(extracted_triples)} content triples + "
            f"{len(ontology_triples)} ontology triples "
            f"= {len(content_triples)} total triples and "
            f"{len(entity_contexts)} entity contexts"
        )

        return content_triples, entity_contexts, extracted_triples

    def _on_extraction_complete(
        self, content_triples, entity_contexts, extracted_triples, duration,
    ):
        labels = dict(processor=self.id, extractor="ontology")
        extraction_duration_metric.labels(**labels).observe(duration)
        extraction_triple_metric.labels(**labels).inc(len(extracted_triples))
        if not extracted_triples:
            extraction_empty_metric.labels(**labels).inc()

    async def extract_with_simplified_format(
        self,
        flow,
        chunk: str,
        ontology_subset: OntologySubset,
        prompt_variables: Dict[str, Any]
    ) -> List[Triple]:
        """Extract triples using simplified entity-relationship-attribute format.

        Args:
            flow: Flow object for accessing services
            chunk: Text chunk to extract from
            ontology_subset: Selected ontology subset
            prompt_variables: Variables for prompt template

        Returns:
            List of Triple objects
        """
        try:
            # Call prompt service with simplified format prompt
            result = await flow("prompt-request").prompt(
                id="extract-with-ontologies",
                variables=prompt_variables
            )

            # extract-with-ontologies is a JSONL prompt, so PromptResult
            # always populates .objects (a list of dicts).  Reading .object
            # (singular) silently gives None for JSONL responses and drops
            # every extraction.
            extraction_response = result.objects

            logger.debug(f"Simplified extraction response: {extraction_response}")

            # Parse response into structured format
            extraction_result = parse_extraction_response(extraction_response)

            if not extraction_result:
                logger.warning("Failed to parse extraction response")
                return []

            logger.info(f"Parsed {len(extraction_result.entities)} entities, "
                       f"{len(extraction_result.relationships)} relationships, "
                       f"{len(extraction_result.attributes)} attributes")

            # Convert to RDF triples
            converter = TripleConverter(ontology_subset, ontology_subset.ontology_id)
            triples = converter.convert_all(extraction_result)

            logger.info(f"Generated {len(triples)} RDF triples from simplified extraction")

            return triples

        except Exception as e:
            logger.error(f"Simplified extraction error: {e}", exc_info=True)
            return []

    def build_extraction_variables(self, chunk: str, ontology_subset: OntologySubset) -> Dict[str, Any]:
        """Build variables for ontology-based extraction prompt template.

        Args:
            chunk: Text chunk to extract from
            ontology_subset: Relevant ontology elements

        Returns:
            Dict with template variables: text, classes, object_properties, datatype_properties
        """
        return {
            "text": chunk,
            "classes": ontology_subset.classes,
            "object_properties": ontology_subset.object_properties,
            "datatype_properties": ontology_subset.datatype_properties
        }

    def parse_and_validate_triples(self, triples_response: List[Any],
                                  ontology_subset: OntologySubset) -> List[Triple]:
        """Parse and validate extracted triples against ontology."""
        validated_triples = []
        ontology_id = ontology_subset.ontology_id

        # Gather entity types for domain/range validation
        entity_types = {}
        for triple_data in triples_response:
            if isinstance(triple_data, dict):
                s = triple_data.get('subject', '')
                p = triple_data.get('predicate', '')
                o = triple_data.get('object', '')
                if s and p and o and (p == "rdf:type" or p == str(RDF_TYPE)):
                    entity_types[s] = o

        for triple_data in triples_response:
            try:
                if isinstance(triple_data, dict):
                    subject = triple_data.get('subject', '')
                    predicate = triple_data.get('predicate', '')
                    object_val = triple_data.get('object', '')

                    if not subject or not predicate or not object_val:
                        continue

                    # Validate against ontology
                    if self.is_valid_triple(subject, predicate, object_val, ontology_subset, entity_types):
                        # Expand URIs before creating Value objects
                        subject_uri = self.expand_uri(subject, ontology_subset, ontology_id)
                        predicate_uri = self.expand_uri(predicate, ontology_subset, ontology_id)

                        # Object might be URI or literal - check before expanding
                        if self.is_uri(object_val) or self.should_expand_as_uri(object_val, ontology_subset):
                            object_uri = self.expand_uri(object_val, ontology_subset, ontology_id)
                            is_object_uri = True
                        else:
                            object_uri = object_val
                            is_object_uri = False

                        # Create Triple object with expanded URIs
                        s_value = make_term(subject_uri, is_uri=True)
                        p_value = make_term(predicate_uri, is_uri=True)
                        o_value = make_term(object_uri, is_uri=is_object_uri)

                        validated_triples.append(Triple(
                            s=s_value,
                            p=p_value,
                            o=o_value
                        ))
                    else:
                        logger.debug(f"Invalid triple: ({subject}, {predicate}, {object_val})")

            except Exception as e:
                logger.error(f"Error parsing triple: {e}")

        return validated_triples

    def should_expand_as_uri(self, value: str, ontology_subset: OntologySubset) -> bool:
        """Check if a value should be treated as URI (not literal).

        Returns True if value is a class name, property name, or entity reference.
        """
        # Check if it's a class or property from ontology
        if value in ontology_subset.classes:
            return True
        if value in ontology_subset.object_properties:
            return True
        if value in ontology_subset.datatype_properties:
            return True
        # Check if it starts with a known prefix
        for prefix in URI_PREFIXES.keys():
            if value.startswith(prefix):
                return True
        # Check if it looks like an entity reference (e.g., "recipe:cornish-pasty")
        if ":" in value and not value.startswith("http"):
            return True
        return False

    def _is_subclass_of(self, cls, target, ontology_subset, max_depth=100):
        """Return True if cls is a subclass of target via subclass_of chain.

        Defends against cycles in ontology data (LLM-generated ontologies may
        emit A subclass_of B, B subclass_of A) with a visited set. A depth cap
        acts as a second line of defense against unbounded chains.
        """
        if cls == target:
            return True
        visited = set()
        curr = cls
        depth = 0
        while curr in ontology_subset.classes and depth < max_depth:
            if curr in visited:
                return False  # cycle detected
            visited.add(curr)
            cls_def = ontology_subset.classes[curr]
            parent = cls_def.get('subclass_of') if isinstance(cls_def, dict) else None
            if parent is None:
                return False
            if parent == target:
                return True
            curr = parent
            depth += 1
        return False

    def is_valid_triple(self, subject: str, predicate: str, object_val: str,
                       ontology_subset: OntologySubset, entity_types: dict = None) -> bool:
        """Validate triple against ontology constraints."""
        if entity_types is None:
            entity_types = {}

        # Special case for rdf:type
        if predicate == "rdf:type" or predicate == str(RDF_TYPE):
            # Check if object is a valid class
            return object_val in ontology_subset.classes

        # Special case for rdfs:label
        if predicate == "rdfs:label" or predicate == str(RDF_LABEL):
            return True  # Labels are always valid

        # Check if predicate is a valid property
        is_obj_prop = predicate in ontology_subset.object_properties
        is_dt_prop = predicate in ontology_subset.datatype_properties

        if not is_obj_prop and not is_dt_prop:
            return False  # Unknown property

        prop_def = ontology_subset.object_properties[predicate] if is_obj_prop else ontology_subset.datatype_properties[predicate]
        if not isinstance(prop_def, dict):
            prop_def = prop_def.__dict__ if hasattr(prop_def, '__dict__') else {}

        # Domain validation
        expected_domain = prop_def.get('domain')
        if expected_domain and subject in entity_types:
            actual_domain = entity_types[subject]
            if actual_domain != expected_domain and not self._is_subclass_of(
                actual_domain, expected_domain, ontology_subset
            ):
                return False

        # Range validation
        if is_obj_prop:
            expected_range = prop_def.get('range')
            if expected_range and object_val in entity_types:
                actual_range = entity_types[object_val]
                if actual_range != expected_range and not self._is_subclass_of(
                    actual_range, expected_range, ontology_subset
                ):
                    return False

        return True

    def expand_uri(self, value: str, ontology_subset: OntologySubset, ontology_id: str = "unknown") -> str:
        """Expand prefix notation or short names to full URIs.

        Args:
            value: Value to expand (e.g., "rdf:type", "Recipe", "has_ingredient")
            ontology_subset: Ontology subset for class/property lookup
            ontology_id: ID of the ontology for constructing instance URIs

        Returns:
            Full URI string
        """
        # Already a full URI
        if value.startswith("http://") or value.startswith("https://"):
            return value

        # Check standard prefixes (rdf:, rdfs:, etc.)
        for prefix, namespace in URI_PREFIXES.items():
            if value.startswith(prefix):
                return namespace + value[len(prefix):]

        # Check if it's an ontology class
        if value in ontology_subset.classes:
            class_def = ontology_subset.classes[value]
            if isinstance(class_def, dict) and 'uri' in class_def and class_def['uri']:
                return class_def['uri']
            # Fallback: construct URI
            return f"https://trustgraph.ai/ontology/{ontology_id}#{value}"

        # Check if it's an ontology property
        if value in ontology_subset.object_properties:
            prop_def = ontology_subset.object_properties[value]
            if isinstance(prop_def, dict) and 'uri' in prop_def and prop_def['uri']:
                return prop_def['uri']
            return f"https://trustgraph.ai/ontology/{ontology_id}#{value}"

        if value in ontology_subset.datatype_properties:
            prop_def = ontology_subset.datatype_properties[value]
            if isinstance(prop_def, dict) and 'uri' in prop_def and prop_def['uri']:
                return prop_def['uri']
            return f"https://trustgraph.ai/ontology/{ontology_id}#{value}"

        # Otherwise, treat as entity instance - construct unique URI
        # Normalize the value for URI (lowercase, replace spaces with hyphens)
        normalized = value.replace(" ", "-").lower()
        return f"https://trustgraph.ai/{ontology_id}/{normalized}"

    def is_uri(self, value: str) -> bool:
        """Check if value is already a full URI."""
        return value.startswith("http://") or value.startswith("https://")

    def build_ontology_triples(self, ontology_subset: OntologySubset) -> List[Triple]:
        """Build triples describing the ontology elements themselves.

        Generates triples for classes and properties so they exist in the knowledge graph.

        Args:
            ontology_subset: The ontology subset used for extraction

        Returns:
            List of Triple objects describing ontology elements
        """
        ontology_triples = []

        # Generate triples for classes
        for class_id, class_def in ontology_subset.classes.items():
            # Get URI for class
            if isinstance(class_def, dict) and 'uri' in class_def and class_def['uri']:
                class_uri = class_def['uri']
            else:
                # Fallback to constructed URI
                class_uri = f"https://trustgraph.ai/ontology/{ontology_subset.ontology_id}#{class_id}"

            # rdf:type owl:Class
            ontology_triples.append(Triple(
                s=make_term(class_uri, is_uri=True),
                p=make_term("http://www.w3.org/1999/02/22-rdf-syntax-ns#type", is_uri=True),
                o=make_term("http://www.w3.org/2002/07/owl#Class", is_uri=True)
            ))

            # rdfs:label
            if isinstance(class_def, dict) and 'labels' in class_def:
                labels = class_def['labels']
                if isinstance(labels, list) and labels:
                    label_val = labels[0].get('value', class_id) if isinstance(labels[0], dict) else str(labels[0])
                    ontology_triples.append(Triple(
                        s=make_term(class_uri, is_uri=True),
                        p=make_term(RDF_LABEL, is_uri=True),
                        o=make_term(label_val, is_uri=False)
                    ))

            # rdfs:comment
            if isinstance(class_def, dict) and 'comment' in class_def and class_def['comment']:
                comment = class_def['comment']
                ontology_triples.append(Triple(
                    s=make_term(class_uri, is_uri=True),
                    p=make_term("http://www.w3.org/2000/01/rdf-schema#comment", is_uri=True),
                    o=make_term(comment, is_uri=False)
                ))

            # rdfs:subClassOf
            if isinstance(class_def, dict) and 'subclass_of' in class_def and class_def['subclass_of']:
                parent = class_def['subclass_of']
                # Get parent URI
                if parent in ontology_subset.classes:
                    parent_class_def = ontology_subset.classes[parent]
                    if isinstance(parent_class_def, dict) and 'uri' in parent_class_def and parent_class_def['uri']:
                        parent_uri = parent_class_def['uri']
                    else:
                        parent_uri = f"https://trustgraph.ai/ontology/{ontology_subset.ontology_id}#{parent}"
                else:
                    parent_uri = f"https://trustgraph.ai/ontology/{ontology_subset.ontology_id}#{parent}"

                ontology_triples.append(Triple(
                    s=make_term(class_uri, is_uri=True),
                    p=make_term("http://www.w3.org/2000/01/rdf-schema#subClassOf", is_uri=True),
                    o=make_term(parent_uri, is_uri=True)
                ))

        # Generate triples for object properties
        for prop_id, prop_def in ontology_subset.object_properties.items():
            # Get URI for property
            if isinstance(prop_def, dict) and 'uri' in prop_def and prop_def['uri']:
                prop_uri = prop_def['uri']
            else:
                prop_uri = f"https://trustgraph.ai/ontology/{ontology_subset.ontology_id}#{prop_id}"

            # rdf:type owl:ObjectProperty
            ontology_triples.append(Triple(
                s=make_term(prop_uri, is_uri=True),
                p=make_term("http://www.w3.org/1999/02/22-rdf-syntax-ns#type", is_uri=True),
                o=make_term("http://www.w3.org/2002/07/owl#ObjectProperty", is_uri=True)
            ))

            # rdfs:label
            if isinstance(prop_def, dict) and 'labels' in prop_def:
                labels = prop_def['labels']
                if isinstance(labels, list) and labels:
                    label_val = labels[0].get('value', prop_id) if isinstance(labels[0], dict) else str(labels[0])
                    ontology_triples.append(Triple(
                        s=make_term(prop_uri, is_uri=True),
                        p=make_term(RDF_LABEL, is_uri=True),
                        o=make_term(label_val, is_uri=False)
                    ))

            # rdfs:comment
            if isinstance(prop_def, dict) and 'comment' in prop_def and prop_def['comment']:
                comment = prop_def['comment']
                ontology_triples.append(Triple(
                    s=make_term(prop_uri, is_uri=True),
                    p=make_term("http://www.w3.org/2000/01/rdf-schema#comment", is_uri=True),
                    o=make_term(comment, is_uri=False)
                ))

            # rdfs:domain
            if isinstance(prop_def, dict) and 'domain' in prop_def and prop_def['domain']:
                domain = prop_def['domain']
                # Get domain class URI
                if domain in ontology_subset.classes:
                    domain_class_def = ontology_subset.classes[domain]
                    if isinstance(domain_class_def, dict) and 'uri' in domain_class_def and domain_class_def['uri']:
                        domain_uri = domain_class_def['uri']
                    else:
                        domain_uri = f"https://trustgraph.ai/ontology/{ontology_subset.ontology_id}#{domain}"
                else:
                    domain_uri = f"https://trustgraph.ai/ontology/{ontology_subset.ontology_id}#{domain}"

                ontology_triples.append(Triple(
                    s=make_term(prop_uri, is_uri=True),
                    p=make_term("http://www.w3.org/2000/01/rdf-schema#domain", is_uri=True),
                    o=make_term(domain_uri, is_uri=True)
                ))

            # rdfs:range
            if isinstance(prop_def, dict) and 'range' in prop_def and prop_def['range']:
                range_val = prop_def['range']
                # Get range class URI
                if range_val in ontology_subset.classes:
                    range_class_def = ontology_subset.classes[range_val]
                    if isinstance(range_class_def, dict) and 'uri' in range_class_def and range_class_def['uri']:
                        range_uri = range_class_def['uri']
                    else:
                        range_uri = f"https://trustgraph.ai/ontology/{ontology_subset.ontology_id}#{range_val}"
                else:
                    range_uri = f"https://trustgraph.ai/ontology/{ontology_subset.ontology_id}#{range_val}"

                ontology_triples.append(Triple(
                    s=make_term(prop_uri, is_uri=True),
                    p=make_term("http://www.w3.org/2000/01/rdf-schema#range", is_uri=True),
                    o=make_term(range_uri, is_uri=True)
                ))

        # Generate triples for datatype properties
        for prop_id, prop_def in ontology_subset.datatype_properties.items():
            # Get URI for property
            if isinstance(prop_def, dict) and 'uri' in prop_def and prop_def['uri']:
                prop_uri = prop_def['uri']
            else:
                prop_uri = f"https://trustgraph.ai/ontology/{ontology_subset.ontology_id}#{prop_id}"

            # rdf:type owl:DatatypeProperty
            ontology_triples.append(Triple(
                s=make_term(prop_uri, is_uri=True),
                p=make_term("http://www.w3.org/1999/02/22-rdf-syntax-ns#type", is_uri=True),
                o=make_term("http://www.w3.org/2002/07/owl#DatatypeProperty", is_uri=True)
            ))

            # rdfs:label
            if isinstance(prop_def, dict) and 'labels' in prop_def:
                labels = prop_def['labels']
                if isinstance(labels, list) and labels:
                    label_val = labels[0].get('value', prop_id) if isinstance(labels[0], dict) else str(labels[0])
                    ontology_triples.append(Triple(
                        s=make_term(prop_uri, is_uri=True),
                        p=make_term(RDF_LABEL, is_uri=True),
                        o=make_term(label_val, is_uri=False)
                    ))

            # rdfs:comment
            if isinstance(prop_def, dict) and 'comment' in prop_def and prop_def['comment']:
                comment = prop_def['comment']
                ontology_triples.append(Triple(
                    s=make_term(prop_uri, is_uri=True),
                    p=make_term("http://www.w3.org/2000/01/rdf-schema#comment", is_uri=True),
                    o=make_term(comment, is_uri=False)
                ))

            # rdfs:domain
            if isinstance(prop_def, dict) and 'domain' in prop_def and prop_def['domain']:
                domain = prop_def['domain']
                # Get domain class URI
                if domain in ontology_subset.classes:
                    domain_class_def = ontology_subset.classes[domain]
                    if isinstance(domain_class_def, dict) and 'uri' in domain_class_def and domain_class_def['uri']:
                        domain_uri = domain_class_def['uri']
                    else:
                        domain_uri = f"https://trustgraph.ai/ontology/{ontology_subset.ontology_id}#{domain}"
                else:
                    domain_uri = f"https://trustgraph.ai/ontology/{ontology_subset.ontology_id}#{domain}"

                ontology_triples.append(Triple(
                    s=make_term(prop_uri, is_uri=True),
                    p=make_term("http://www.w3.org/2000/01/rdf-schema#domain", is_uri=True),
                    o=make_term(domain_uri, is_uri=True)
                ))

            # rdfs:range (datatype)
            if isinstance(prop_def, dict) and 'range' in prop_def and prop_def['range']:
                range_val = prop_def['range']
                # Range for datatype properties is usually xsd:string, xsd:int, etc.
                if range_val.startswith('xsd:'):
                    range_uri = f"http://www.w3.org/2001/XMLSchema#{range_val[4:]}"
                else:
                    range_uri = range_val

                ontology_triples.append(Triple(
                    s=make_term(prop_uri, is_uri=True),
                    p=make_term("http://www.w3.org/2000/01/rdf-schema#range", is_uri=True),
                    o=make_term(range_uri, is_uri=True)
                ))

        logger.info(f"Generated {len(ontology_triples)} triples describing ontology elements")
        return ontology_triples

    def build_entity_contexts(self, triples: List[Triple]) -> List[EntityContext]:
        """Build entity contexts from extracted triples.

        Collects rdfs:label and definition properties for each entity to create
        contextual descriptions for embedding.

        Args:
            triples: List of extracted triples

        Returns:
            List of EntityContext objects
        """
        # Group triples by subject to collect entity information
        entity_data = {}  # subject_uri -> {labels: [], definitions: [], rdf_types: []}

        for triple in triples:
            subject_uri = triple.s.iri if triple.s.type == IRI else triple.s.value
            predicate_uri = triple.p.iri if triple.p.type == IRI else triple.p.value
            object_val = triple.o.value if triple.o.type == LITERAL else triple.o.iri

            # Initialize entity data if not exists
            if subject_uri not in entity_data:
                entity_data[subject_uri] = {
                    'labels': [], 'definitions': [], 'rdf_types': [],
                }

            # Collect labels (rdfs:label)
            if predicate_uri == RDF_LABEL:
                if triple.o.type == LITERAL:  # Labels are literals
                    entity_data[subject_uri]['labels'].append(object_val)

            # Collect definitions (skos:definition, schema:description)
            elif predicate_uri == DEFINITION or predicate_uri == "https://schema.org/description":
                if triple.o.type == LITERAL:
                    entity_data[subject_uri]['definitions'].append(object_val)

            # Collect RDF types
            elif predicate_uri == RDF_TYPE:
                if triple.o.type == IRI:
                    entity_data[subject_uri]['rdf_types'].append(triple.o.iri)

        # Build EntityContext objects
        entity_contexts = []
        for subject_uri, data in entity_data.items():
            # Build context text from labels and definitions
            context_parts = []

            if data['labels']:
                context_parts.append(f"Label: {data['labels'][0]}")

            if data['definitions']:
                context_parts.extend(data['definitions'])

            # Only create EntityContext if we have meaningful context
            if context_parts:
                context_text = ". ".join(context_parts)
                entity_contexts.append(EntityContext(
                    entity=make_term(subject_uri, is_uri=True),
                    context=context_text,
                    rdf_type=data['rdf_types'],
                ))

        logger.debug(f"Built {len(entity_contexts)} entity contexts from {len(triples)} triples")
        return entity_contexts

    @staticmethod
    def add_args(parser):
        parser.add_argument(
            '--top-k',
            type=int,
            default=10,
            help='Number of top ontology elements to retrieve (default: 10)'
        )
        parser.add_argument(
            '--similarity-threshold',
            type=float,
            default=0.3,
            help='Similarity threshold for ontology matching (default: 0.3, range: 0.0-1.0)'
        )
        ExtractionServiceBase.add_args(parser)


def run():
    Processor.launch(default_ident, __doc__)
