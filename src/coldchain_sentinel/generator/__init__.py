"""Synthetic dataset generator for ColdChain Sentinel."""

from coldchain_sentinel.generator.config import (
    DATASET_VERSION,
    DEFAULT_PRODUCTS,
    GENERATOR_VERSION,
    AnomalyConfig,
    ExcursionScenarioConfig,
    GeneratorConfig,
    ProductConfig,
    default_bronze_output_dir,
    get_profile_config,
)
from coldchain_sentinel.generator.exporter import GenerationResult, generate_dataset

__all__ = [
    "AnomalyConfig",
    "DATASET_VERSION",
    "DEFAULT_PRODUCTS",
    "ExcursionScenarioConfig",
    "GENERATOR_VERSION",
    "GenerationResult",
    "GeneratorConfig",
    "ProductConfig",
    "default_bronze_output_dir",
    "generate_dataset",
    "get_profile_config",
]
