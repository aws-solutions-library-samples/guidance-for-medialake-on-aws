"""Graph result domain models — pure Python, no AWS imports.

These dataclasses represent the domain models returned by the
EntityAnalyticsGateway when querying the Neptune graph for graph
traversals, shortest paths, semantic search hits, and identity resolution.

All models are intentionally plain Python dataclasses with no dependency
on AWS SDKs, Pydantic, or any infrastructure libraries, following the
domain layer isolation rule.
"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class GraphNode:
    """A node (vertex) in a graph traversal result.

    Represents any vertex returned from the Neptune graph — Entity, Asset,
    Collection, or Component — with its label and arbitrary properties.
    """

    id: str
    label: str
    properties: dict = field(default_factory=dict)


@dataclass
class GraphEdge:
    """An edge (relationship) in a graph traversal result.

    Represents a directed relationship between two nodes with its label
    and arbitrary properties (e.g., confidence, relationship_type).
    """

    id: str
    source: str
    target: str
    label: str
    properties: dict = field(default_factory=dict)


@dataclass
class GraphResult:
    """Complete graph traversal result containing nodes and edges.

    Returned by EntityAnalyticsGateway.get_entity_graph() for
    GET /entities/{id}/graph responses.
    """

    nodes: list[GraphNode] = field(default_factory=list)
    edges: list[GraphEdge] = field(default_factory=list)
    #: True incident-edge count per node id, for the nodes the read expanded. A paged
    #: read ships at most one page of each node's edges, so the shipped edges alone
    #: would under-report what a hub withholds.
    degrees: dict[str, int] = field(default_factory=dict)


@dataclass
class EntityNode:
    """An entity with its properties mapping.

    Used for find_related_entities results.
    """

    id: str
    name: str
    entity_type: str
    properties: dict = field(default_factory=dict)


@dataclass
class ScoredEntity:
    """An entity with a cosine similarity score from semantic search.

    Returned by EntityVectorGateway.semantic_search() for
    GET /entities/search/semantic responses, ordered by descending score.
    """

    entity_id: str
    name: str
    entity_type: str
    score: float


@dataclass
class MatchScore:
    """Structural match score for identity resolution.

    Represents the similarity between a new entity and a candidate entity
    based on shared external IDs, shared edges, and graph proximity.
    Returned by EntityAnalyticsGateway.structural_match().

    ``name_similarity`` is a separate, non-structural signal filled in by the
    worker after Pass 2 (never by Neptune). It exists because the graph is the
    wrong place to compare names: two spellings of one journalist recorded in
    two different assets live in disjoint subgraphs, so they share no external
    id, no edge and have infinite distance — every structural term is zero and
    the pair is invisible to ``combined_score``. Name similarity is what lets
    the resolver still route such a pair to human review. It is deliberately
    kept out of ``combined_score`` so that a mere name resemblance can never
    reach the auto-merge threshold — only genuine structural evidence can.
    """

    candidate_id: str
    combined_score: float
    shared_external_ids: int
    shared_edges: int
    graph_proximity: float
    name_similarity: float = 0.0
