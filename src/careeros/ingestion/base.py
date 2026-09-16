from abc import ABC, abstractmethod
from collections.abc import AsyncIterator

from careeros.models.job import CollectedJob


class JobCollector(ABC):
    """Contract implemented by every job source.

    Collectors perform transport and source-level normalization only. They do not write to
    the database, infer skills, or rank jobs.
    """

    source_type: str
    source_key: str

    @abstractmethod
    def collect(self) -> AsyncIterator[CollectedJob]:
        """Yield normalized jobs from the source."""
        raise NotImplementedError
