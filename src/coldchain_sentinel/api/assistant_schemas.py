"""Request and response schemas for the authenticated RAG assistant."""

from pydantic import BaseModel, ConfigDict, Field, field_validator


class AssistantAskRequest(BaseModel):
    question: str = Field(min_length=1, max_length=2000)

    @field_validator("question")
    @classmethod
    def question_must_not_be_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("Question must not be blank.")
        return value.strip()


class AssistantCitation(BaseModel):
    citation_id: str
    chunk_id: int
    source_path: str
    source_name: str
    section_title: str | None
    chunk_index: int
    relevance: float
    excerpt: str


class AssistantRetrievalMetadata(BaseModel):
    retrieved_count: int
    top_k: int
    relevance_threshold: float
    highest_relevance: float | None


class AssistantAskResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    answer: str
    abstained: bool
    citations: list[AssistantCitation]
    retrieval: AssistantRetrievalMetadata
