"""
Keeps implementation of different build strategies
"""

import hashlib
import logging
import os
import os.path
import pathlib
import shutil
from abc import ABC, abstractmethod
from contextlib import contextmanager
from copy import deepcopy
from typing import Any, Callable, Dict, Iterator, List, Optional, Set, Tuple, TypeVar, cast

from samcli.commands._utils.experimental import ExperimentalFlag, is_experimental_enabled
from samcli.lib.build.build_graph import (
    DEFAULT_DEPENDENCIES_DIR,
    AbstractBuildDefinition,
    BuildGraph,
    FunctionBuildDefinition,
    LayerBuildDefinition,
    MicrovmImageBuildDefinition,
    get_build_definition_dir,
)
from samcli.lib.build.dependency_hash_generator import PYTHON_UV_BUILD_METHOD, DependencyHashGenerator
from samcli.lib.build.exceptions import (
    BuildError,
    BuildInsideContainerError,
    MissingBuildMethodException,
    UnsupportedBuilderLibraryVersionError,
)
from samcli.lib.build.utils import warn_on_invalid_architecture
from samcli.lib.build.workflow_config import UnsupportedBuilderException, UnsupportedRuntimeException
from samcli.lib.utils import osutils
from samcli.lib.utils.architecture import X86_64
from samcli.lib.utils.async_utils import AsyncContext
from samcli.lib.utils.hash import dir_checksum
from samcli.lib.utils.packagetype import IMAGE, ZIP

LOG = logging.getLogger(__name__)

# type definition which can be used in generic types for FunctionBuildDefinition, LayerBuildDefinition,
# and MicrovmImageBuildDefinition
BuildDefinitionType = TypeVar(
    "BuildDefinitionType", FunctionBuildDefinition, LayerBuildDefinition, MicrovmImageBuildDefinition
)

# Build failures that are attributable to specific resources. When one of these escapes a strategy
# without resource_names already set, we tag it with the in-flight definition's resources so the
# structured (JSON) failure document can report error.resources.
_RESOURCE_ATTRIBUTABLE_BUILD_ERRORS = (
    BuildError,
    UnsupportedRuntimeException,
    UnsupportedBuilderException,
    BuildInsideContainerError,
    UnsupportedBuilderLibraryVersionError,
)


@contextmanager
def _attribute_build_failure_to(full_paths: List[str]) -> Iterator[None]:
    """
    Tag any resource-attributable build failure raised in the block with ``full_paths`` (unless it
    already carries resource_names). A collapsed build definition can hold several functions, so the
    full list keeps every affected resource in the failure document. Used by DefaultBuildStrategy and
    IncrementalBuildStrategy's pre-delegation work so attribution is consistent across strategies.
    """
    try:
        yield
    except _RESOURCE_ATTRIBUTABLE_BUILD_ERRORS as ex:
        if getattr(ex, "resource_names", None) is None:
            ex.resource_names = full_paths
        raise


def clean_redundant_folders(base_dir: str, uuids: Set[str]) -> None:
    """
    Compares existing folders inside base_dir and removes the ones which is not in the uuids set.

    Parameters
    ----------
    base_dir : str
        Base directory that it will be operating
    uuids : Set[str]
        Expected folder names. If any folder name in the base_dir is not present in this Set, it will be deleted.
    """
    base_dir_path = pathlib.Path(base_dir)

    if not base_dir_path.exists():
        return

    for full_dir_path in base_dir_path.iterdir():
        if full_dir_path.name not in uuids and full_dir_path.is_dir():
            LOG.debug("Cleaning up redundant folder %s, which is not related to any function or layer", full_dir_path)
            shutil.rmtree(pathlib.Path(base_dir, full_dir_path.name))


class BuildStrategy(ABC):
    """
    Base class for BuildStrategy
    Keeps basic implementation of build, build_functions, build_layers, and build_microvm_images
    """

    def __init__(self, build_graph: BuildGraph) -> None:
        self._build_graph = build_graph

    def __enter__(self) -> None:
        pass

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        pass

    def build(self) -> Dict[str, str]:
        """
        Builds all functions, layers, and MicrovmImages in the given build graph
        """
        result = {}
        with self:
            result.update(self._build_layers(self._build_graph))
            result.update(self._build_functions(self._build_graph))
            result.update(self._build_microvm_images(self._build_graph))

        return result

    def _build_functions(self, build_graph: BuildGraph) -> Dict[str, str]:
        """
        Iterates through build graph and runs each unique build and copies outcome to the corresponding function folder
        """
        function_build_results = {}
        for build_definition in build_graph.get_function_build_definitions():
            function_build_results.update(self.build_single_function_definition(build_definition))

        return function_build_results

    @abstractmethod
    def build_single_function_definition(self, build_definition: FunctionBuildDefinition) -> Dict[str, str]:
        """
        Builds single function definition and returns dictionary which contains function name as key,
        build location as value
        """

    def _build_layers(self, build_graph: BuildGraph) -> Dict[str, str]:
        """
        Iterates through build graph and runs each unique build and copies outcome to the corresponding layer folder
        """
        layer_build_results = {}
        for layer_definition in build_graph.get_layer_build_definitions():
            layer_build_results.update(self.build_single_layer_definition(layer_definition))

        return layer_build_results

    @abstractmethod
    def build_single_layer_definition(self, layer_definition: LayerBuildDefinition) -> Dict[str, str]:
        """
        Builds single layer definition and returns dictionary which contains layer name as key,
        build location as value
        """

    def _build_microvm_images(self, build_graph: BuildGraph) -> Dict[str, str]:
        """
        Iterates through build graph and runs each unique build for MicrovmImage resources
        """
        microvm_build_results = {}
        for microvm_definition in build_graph.get_microvm_image_build_definitions():
            microvm_build_results.update(self.build_single_microvm_image_definition(microvm_definition))

        return microvm_build_results

    @abstractmethod
    def build_single_microvm_image_definition(self, microvm_definition: MicrovmImageBuildDefinition) -> Dict[str, str]:
        """
        Builds single MicrovmImage definition and returns dictionary which contains MicrovmImage full path as key,
        Docker image tag as value
        """


class DefaultBuildStrategy(BuildStrategy):
    """
    Default build strategy, loops over given build graph for each function, layer, and MicrovmImage,
    and builds each of them one by one
    """

    def __init__(
        self,
        build_graph: BuildGraph,
        build_dir: str,
        build_function: Callable[
            [str, str, Optional[str], str, str, str, Optional[str], str, dict, dict, Optional[str], bool], str
        ],
        build_layer: Callable[[str, str, str, List[str], str, str, dict, Optional[str], bool, Optional[Dict]], str],
        build_microvm_image: Callable[[str, str, str], str],
        cached: bool = False,
    ) -> None:
        super().__init__(build_graph)
        self._build_dir = build_dir
        self._build_function = build_function
        self._build_layer = build_layer
        self._build_microvm_image = build_microvm_image
        self._cached = cached

    def build_single_function_definition(self, build_definition: FunctionBuildDefinition) -> Dict[str, str]:
        """
        Build the unique definition and then copy the artifact to the corresponding function folder
        """
        # Functions sharing runtime + CodeUri + metadata collapse into one build definition, so one
        # failure can affect several; report all of them, not just the first.
        with _attribute_build_failure_to([function.full_path for function in build_definition.functions]):
            return self._do_build_single_function_definition(build_definition)

    def _do_build_single_function_definition(self, build_definition: FunctionBuildDefinition) -> Dict[str, str]:
        """
        Internal implementation of build_single_function_definition
        """
        function_build_results = {}
        LOG.info(
            "Building codeuri: %s runtime: %s architecture: %s functions: %s",
            build_definition.codeuri,
            build_definition.runtime,
            build_definition.architecture,
            build_definition.get_resource_full_paths(),
        )

        # build into one of the functions from this build definition
        single_full_path = build_definition.get_full_path()
        single_build_dir = build_definition.get_build_dir(self._build_dir)

        LOG.debug("Building to following folder %s", single_build_dir)

        # we should create a copy and pass it down, otherwise additional env vars like LAMBDA_BUILDERS_LOG_LEVEL
        # will make cache invalid all the time
        container_env_vars = deepcopy(build_definition.env_vars)

        # when a function is passed here, it is ZIP function, codeuri and runtime are not None
        result = self._build_function(
            build_definition.get_function_name(),
            build_definition.codeuri,  # type: ignore
            build_definition.imageuri,
            build_definition.packagetype,
            build_definition.runtime,  # type: ignore
            build_definition.architecture,
            build_definition.get_handler_name(),
            single_build_dir,
            build_definition.metadata,
            container_env_vars,
            build_definition.dependencies_dir if self._cached else None,
            build_definition.download_dependencies,
        )
        function_build_results[single_full_path] = result

        # copy results to other functions
        if build_definition.packagetype == ZIP:
            for function in build_definition.functions:
                if function.full_path != single_full_path:
                    # for zip function we need to refer over the result
                    # artifacts directory which have built as the action above
                    if is_experimental_enabled(ExperimentalFlag.BuildPerformance):
                        LOG.debug(
                            "Using previously build shared location %s for function %s", result, function.full_path
                        )
                        function_build_results[function.full_path] = result
                    else:
                        # for zip function we need to copy over the artifacts
                        # artifacts directory will be created by the builder
                        artifacts_dir = function.get_build_dir(self._build_dir)
                        LOG.debug("Copying artifacts from %s to %s", single_build_dir, artifacts_dir)
                        osutils.copytree(single_build_dir, artifacts_dir)
                        function_build_results[function.full_path] = artifacts_dir
        elif build_definition.packagetype == IMAGE:
            for function in build_definition.functions:
                if function.full_path != single_full_path:
                    # for image function, we just need to copy the image tag
                    function_build_results[function.full_path] = result

        return function_build_results

    def build_single_layer_definition(self, layer_definition: LayerBuildDefinition) -> Dict[str, str]:
        """
        Build the unique definition and then copy the artifact to the corresponding layer folder
        """
        with _attribute_build_failure_to([layer_definition.full_path]):
            return self._do_build_single_layer_definition(layer_definition)

    def _do_build_single_layer_definition(self, layer_definition: LayerBuildDefinition) -> Dict[str, str]:
        """
        Internal implementation of build_single_layer_definition
        """
        layer = layer_definition.layer
        LOG.info("Building layer '%s'", layer.full_path)
        if layer.build_method is None:
            raise MissingBuildMethodException(
                f"Layer {layer.full_path} cannot be build without BuildMethod. "
                f"Please provide BuildMethod in Metadata."
            )

        if layer.build_method == "makefile":
            warn_on_invalid_architecture(layer_definition)

        # There are two cases where we'd like to warn the customer
        # 1. Compatible Architectures is only x86 (or not present) but Build Architecture is arm64
        # 2. Build Architecture is x86 (or not present) but Compatible Architectures is only arm64

        build_architecture = layer.build_architecture or X86_64
        compatible_architectures = layer.compatible_architectures or [X86_64]

        if build_architecture not in compatible_architectures:
            LOG.warning(
                "WARNING: Layer '%s' has BuildArchitecture %s, which is not listed in CompatibleArchitectures",
                layer.layer_id,
                build_architecture,
            )
        single_build_dir = layer.get_build_dir(self._build_dir)
        # when a layer is passed here, it is ZIP function, codeuri and runtime are not None
        # codeuri and compatible_runtimes are not None
        return {
            layer.full_path: self._build_layer(
                layer.name,
                layer.codeuri,  # type: ignore
                layer.build_method,
                layer.compatible_runtimes,  # type: ignore
                layer.build_architecture,
                single_build_dir,
                layer_definition.env_vars,
                layer_definition.dependencies_dir if self._cached else None,
                layer_definition.download_dependencies,
                layer.metadata,
            )
        }

    def build_single_microvm_image_definition(self, microvm_definition: MicrovmImageBuildDefinition) -> Dict[str, str]:
        """
        Build a single MicrovmImage definition via docker build.
        """
        microvm_image = microvm_definition.microvm_image
        if not microvm_image or not microvm_image.architecture:
            LOG.warning(
                "Skipping MicrovmImage build: missing image or architecture for definition %s",
                microvm_definition.code_uri,
            )
            return {}
        with _attribute_build_failure_to([microvm_image.full_path]):
            LOG.info(
                "Building MicrovmImage: %s from %s",
                microvm_image.full_path,
                microvm_definition.code_uri,
            )

            result = self._build_microvm_image(
                microvm_image.full_path, microvm_definition.code_uri, microvm_image.architecture
            )
        return {microvm_image.full_path: result}


class CachedBuildStrategy(BuildStrategy):
    """
    Cached implementation of Build Strategy
    For each function and layer, it first checks if there is a valid cache, and if there is, it copies from previous
    build. If caching is invalid, it builds function or layer from scratch and updates cache folder and hash of the
    function or layer.
    For actual building, it uses delegate implementation
    """

    def __init__(
        self,
        build_graph: BuildGraph,
        delegate_build_strategy: BuildStrategy,
        base_dir: str,
        build_dir: str,
        cache_dir: str,
    ) -> None:
        super().__init__(build_graph)
        self._delegate_build_strategy = delegate_build_strategy
        self._base_dir = base_dir
        self._build_dir = build_dir
        self._cache_dir = cache_dir

    def build(self) -> Dict[str, str]:
        result = {}
        with self._delegate_build_strategy:
            result.update(super().build())
        return result

    def build_single_function_definition(self, build_definition: FunctionBuildDefinition) -> Dict[str, str]:
        """
        Builds single function definition with caching
        """
        if build_definition.packagetype == IMAGE:
            return self._delegate_build_strategy.build_single_function_definition(build_definition)

        code_dir = str(pathlib.Path(self._base_dir, cast(str, build_definition.codeuri)).resolve())
        source_hash = dir_checksum(code_dir, ignore_list=[".aws-sam"], hash_generator=hashlib.sha256())
        cache_function_dir = pathlib.Path(get_build_definition_dir(self._cache_dir, build_definition.uuid))
        function_build_results = {}

        if not cache_function_dir.exists() or build_definition.source_hash != source_hash:
            LOG.info(
                "Cache is invalid, running build and copying resources for following functions (%s)",
                build_definition.get_resource_full_paths(),
            )
            build_result = self._delegate_build_strategy.build_single_function_definition(build_definition)
            function_build_results.update(build_result)

            if cache_function_dir.exists():
                shutil.rmtree(str(cache_function_dir))

            build_definition.source_hash = source_hash
            # Since all the build contents are same for a build definition, just copy any one of them into the cache
            for _, value in build_result.items():
                osutils.copytree(value, str(cache_function_dir))
                break
        else:
            LOG.info(
                "Valid cache found, copying previously built resources for following functions (%s)",
                build_definition.get_resource_full_paths(),
            )
            if is_experimental_enabled(ExperimentalFlag.BuildPerformance):
                first_function_artifacts_dir: Optional[str] = None
                for function in build_definition.functions:
                    if not first_function_artifacts_dir:
                        # artifacts directory will be created by the builder
                        artifacts_dir = build_definition.get_build_dir(self._build_dir)
                        LOG.debug("Linking artifacts from %s to %s", cache_function_dir, artifacts_dir)
                        osutils.create_symlink_or_copy(str(cache_function_dir), artifacts_dir)
                        function_build_results[function.full_path] = artifacts_dir
                        first_function_artifacts_dir = artifacts_dir
                    else:
                        LOG.debug(
                            "Function (%s) build folder is updated to %s",
                            function.full_path,
                            first_function_artifacts_dir,
                        )
                        function_build_results[function.full_path] = first_function_artifacts_dir
            else:
                for function in build_definition.functions:
                    # artifacts directory will be created by the builder
                    artifacts_dir = function.get_build_dir(self._build_dir)
                    LOG.debug("Copying artifacts from %s to %s", cache_function_dir, artifacts_dir)
                    osutils.copytree(str(cache_function_dir), artifacts_dir)
                    function_build_results[function.full_path] = artifacts_dir

        return function_build_results

    def build_single_layer_definition(self, layer_definition: LayerBuildDefinition) -> Dict[str, str]:
        """
        Builds single layer definition with caching
        """

        code_dir = str(pathlib.Path(self._base_dir, cast(str, layer_definition.codeuri)).resolve())
        source_hash = dir_checksum(code_dir, ignore_list=[".aws-sam"], hash_generator=hashlib.sha256())
        cache_function_dir = pathlib.Path(get_build_definition_dir(self._cache_dir, layer_definition.uuid))
        layer_build_result = {}

        if not cache_function_dir.exists() or layer_definition.source_hash != source_hash:
            LOG.info(
                "Cache is invalid, running build and copying resources for following layers (%s)",
                layer_definition.get_resource_full_paths(),
            )
            build_result = self._delegate_build_strategy.build_single_layer_definition(layer_definition)
            layer_build_result.update(build_result)

            if cache_function_dir.exists():
                shutil.rmtree(str(cache_function_dir))

            layer_definition.source_hash = source_hash
            # Since all the build contents are same for a build definition, just copy any one of them into the cache
            for _, value in build_result.items():
                osutils.copytree(value, str(cache_function_dir))
                break
        else:
            LOG.info(
                "Valid cache found, copying previously built resources for following layers (%s)",
                layer_definition.get_resource_full_paths(),
            )
            # artifacts directory will be created by the builder
            artifacts_dir = layer_definition.layer.get_build_dir(self._build_dir)

            if is_experimental_enabled(ExperimentalFlag.BuildPerformance):
                LOG.debug("Linking artifacts folder from %s to %s", cache_function_dir, artifacts_dir)
                osutils.create_symlink_or_copy(str(cache_function_dir), artifacts_dir)
            else:
                LOG.debug("Copying artifacts from %s to %s", cache_function_dir, artifacts_dir)
                osutils.copytree(str(cache_function_dir), artifacts_dir)
            layer_build_result[layer_definition.layer.full_path] = artifacts_dir

        return layer_build_result

    def _clean_redundant_cached(self) -> None:
        """
        clean the redundant cached folder
        """
        uuids = {bd.uuid for bd in self._build_graph.get_function_build_definitions()}
        uuids.update({ld.uuid for ld in self._build_graph.get_layer_build_definitions()})
        clean_redundant_folders(self._cache_dir, uuids)

    def build_single_microvm_image_definition(self, microvm_definition: MicrovmImageBuildDefinition) -> Dict[str, str]:
        """
        Builds single MicrovmImage definition. Delegates to the underlying build strategy since
        Docker has its own layer caching.
        """
        if microvm_definition.microvm_image:
            LOG.info(
                "MicrovmImage %s is not cached by SAM CLI; Docker's layer cache is used",
                microvm_definition.microvm_image.full_path,
            )
        return self._delegate_build_strategy.build_single_microvm_image_definition(microvm_definition)


class ParallelBuildStrategy(BuildStrategy):
    """
    Parallel implementation of Build Strategy
    This strategy runs each build in parallel.
    For actual build implementation it calls delegate implementation (could be one of the other Build Strategy)
    """

    def __init__(
        self,
        build_graph: BuildGraph,
        delegate_build_strategy: BuildStrategy,
    ) -> None:
        super().__init__(build_graph)
        self._delegate_build_strategy = delegate_build_strategy

    def build(self) -> Dict[str, str]:
        with self._delegate_build_strategy:
            return super().build()

    def _build_layers(self, build_graph: BuildGraph) -> Dict[str, str]:
        return self._run_builds_async(self.build_single_layer_definition, build_graph.get_layer_build_definitions())

    def _build_functions(self, build_graph: BuildGraph) -> Dict[str, str]:
        return self._run_builds_async(
            self.build_single_function_definition, build_graph.get_function_build_definitions()
        )

    def _build_microvm_images(self, build_graph: BuildGraph) -> Dict[str, str]:
        return self._run_builds_async(
            self.build_single_microvm_image_definition, build_graph.get_microvm_image_build_definitions()
        )

    @staticmethod
    def _run_builds_async(
        build_method: Callable[[BuildDefinitionType], Dict[str, str]],
        build_definitions: Tuple[BuildDefinitionType, ...],
    ) -> Dict[str, str]:
        """Builds given list of build definitions in async and return the result"""
        if not build_definitions:
            return dict()

        async_context = AsyncContext()
        for build_definition in build_definitions:
            async_context.add_async_task(build_method, build_definition)
        async_results = async_context.run_async()

        build_result: Dict[str, str] = dict()
        for async_result in async_results:
            build_result.update(async_result)
        return build_result

    def build_single_layer_definition(self, layer_definition: LayerBuildDefinition) -> Dict[str, str]:
        return self._delegate_build_strategy.build_single_layer_definition(layer_definition)

    def build_single_function_definition(self, build_definition: FunctionBuildDefinition) -> Dict[str, str]:
        return self._delegate_build_strategy.build_single_function_definition(build_definition)

    def build_single_microvm_image_definition(self, microvm_definition: MicrovmImageBuildDefinition) -> Dict[str, str]:
        return self._delegate_build_strategy.build_single_microvm_image_definition(microvm_definition)


class IncrementalBuildStrategy(BuildStrategy):
    """
    Incremental build is supported for certain runtimes in aws-lambda-builders, with dependencies_dir (str)
    and download_dependencies (bool) options.

    This build strategy sets whether we need to download dependencies again (download_dependencies option) by comparing
    the hash of the manifest file of the given runtime as well as the dependencies directory location
    (dependencies_dir option).
    """

    def __init__(
        self,
        build_graph: BuildGraph,
        delegate_build_strategy: BuildStrategy,
        base_dir: str,
        manifest_path_override: Optional[str],
    ):
        super().__init__(build_graph)
        self._delegate_build_strategy = delegate_build_strategy
        self._base_dir = base_dir
        self._manifest_path_override = manifest_path_override

    def build(self) -> Dict[str, str]:
        result = {}
        with self, self._delegate_build_strategy:
            result.update(super().build())
        return result

    def build_single_function_definition(self, build_definition: FunctionBuildDefinition) -> Dict[str, str]:
        # The manifest pre-check runs before delegating and can raise before the delegate's own
        # attribution, so wrap both to keep error.resources on --cached/--incremental failures.
        build_method = (build_definition.metadata or {}).get("BuildMethod")
        with _attribute_build_failure_to([function.full_path for function in build_definition.functions]):
            self._check_whether_manifest_is_changed(
                build_definition,
                build_definition.codeuri,
                build_definition.runtime,
                build_method,
            )
            result = self._delegate_build_strategy.build_single_function_definition(build_definition)
        self._create_empty_dependencies_dir(
            build_definition, build_definition.codeuri, build_definition.runtime, build_method
        )
        self._refresh_uv_manifest_hash(
            build_definition, build_definition.codeuri, build_definition.runtime, build_method
        )
        return result

    def build_single_layer_definition(self, layer_definition: LayerBuildDefinition) -> Dict[str, str]:
        with _attribute_build_failure_to([layer_definition.full_path]):
            self._check_whether_manifest_is_changed(
                layer_definition, layer_definition.codeuri, layer_definition.build_method
            )
            result = self._delegate_build_strategy.build_single_layer_definition(layer_definition)
        self._create_empty_dependencies_dir(layer_definition, layer_definition.codeuri, layer_definition.build_method)
        self._refresh_uv_manifest_hash(layer_definition, layer_definition.codeuri, layer_definition.build_method)
        return result

    def build_single_microvm_image_definition(self, microvm_definition: MicrovmImageBuildDefinition) -> Dict[str, str]:
        return self._delegate_build_strategy.build_single_microvm_image_definition(microvm_definition)

    def _check_whether_manifest_is_changed(
        self,
        build_definition: AbstractBuildDefinition,
        codeuri: Optional[str],
        runtime: Optional[str],
        build_method: Optional[str] = None,
    ) -> None:
        """
        Checks whether the manifest file have been changed by comparing its hash with previously stored one and updates
        download_dependencies property of build definition to True, if it is changed
        """
        manifest_hash = DependencyHashGenerator(
            cast(str, codeuri),
            self._base_dir,
            cast(str, runtime),
            self._manifest_path_override,
            build_method=build_method,
        ).hash

        is_manifest_changed = True
        is_dependencies_dir_missing = True
        if manifest_hash:
            is_manifest_changed = manifest_hash != build_definition.manifest_hash
            is_dependencies_dir_missing = not os.path.exists(build_definition.dependencies_dir)
            if is_manifest_changed or is_dependencies_dir_missing:
                build_definition.manifest_hash = manifest_hash
                LOG.info(
                    "Manifest file is changed (new hash: %s) or dependency folder (%s) is missing for (%s), "
                    "downloading dependencies and copying/building source",
                    manifest_hash,
                    build_definition.dependencies_dir,
                    build_definition.get_resource_full_paths(),
                )
            else:
                LOG.info(
                    "Manifest is not changed for (%s), running incremental build",
                    build_definition.get_resource_full_paths(),
                )

        build_definition.download_dependencies = is_manifest_changed or is_dependencies_dir_missing

    def _create_empty_dependencies_dir(
        self,
        build_definition: AbstractBuildDefinition,
        codeuri: Optional[str],
        runtime: Optional[str],
        build_method: Optional[str] = None,
    ) -> None:
        """
        pip doesn't create the dependencies folder when requirements.txt lists no packages, and a missing folder
        makes every following build run pip again. Creates it after a successful build of such a function or layer.
        """
        # Only the pip workflow: other Python build methods don't necessarily fill the dependencies folder
        if not (runtime or "").startswith("python") or build_method not in (None, runtime):
            return

        manifest = pathlib.Path(self._base_dir, cast(str, codeuri), self._manifest_path_override or "requirements.txt")
        if not manifest.is_file():
            return

        lines = manifest.read_bytes().splitlines()
        if all(not line.strip() or line.strip().startswith(b"#") for line in lines):
            os.makedirs(build_definition.dependencies_dir, exist_ok=True)

    def _refresh_uv_manifest_hash(
        self,
        build_definition: AbstractBuildDefinition,
        codeuri: Optional[str],
        runtime: Optional[str],
        build_method: Optional[str] = None,
    ) -> None:
        """
        uv creates uv.lock in the source when a project has none, so store the hash taken after the build;
        otherwise the next unchanged build sees the new lock and downloads dependencies again
        """
        if not build_definition.download_dependencies or PYTHON_UV_BUILD_METHOD not in (build_method, runtime):
            return
        manifest_hash = DependencyHashGenerator(
            cast(str, codeuri),
            self._base_dir,
            cast(str, runtime),
            self._manifest_path_override,
            build_method=build_method,
        ).hash
        if manifest_hash:
            build_definition.manifest_hash = manifest_hash

    def _clean_redundant_dependencies(self) -> None:
        """
        Update build definitions with possible new manifest hash information and clean the redundant dependencies folder
        """
        uuids = {bd.uuid for bd in self._build_graph.get_function_build_definitions()}
        uuids.update({ld.uuid for ld in self._build_graph.get_layer_build_definitions()})
        clean_redundant_folders(DEFAULT_DEPENDENCIES_DIR, uuids)


class CachedOrIncrementalBuildStrategyWrapper(BuildStrategy):
    """
    A wrapper class which holds instance of CachedBuildStrategy and IncrementalBuildStrategy
    to select one of them during function or layer build, depending on the runtime that they are using
    """

    SUPPORTED_RUNTIME_PREFIXES: Set[str] = {
        "python",
        "ruby",
        "nodejs",
    }

    def __init__(
        self,
        build_graph: BuildGraph,
        delegate_build_strategy: BuildStrategy,
        base_dir: str,
        build_dir: str,
        cache_dir: str,
        manifest_path_override: Optional[str],
        is_building_specific_resource: bool,
        use_container: bool,
    ):
        super().__init__(build_graph)
        self._incremental_build_strategy = IncrementalBuildStrategy(
            build_graph,
            delegate_build_strategy,
            base_dir,
            manifest_path_override,
        )
        self._cached_build_strategy = CachedBuildStrategy(
            build_graph,
            delegate_build_strategy,
            base_dir,
            build_dir,
            cache_dir,
        )
        self._is_building_specific_resource = is_building_specific_resource
        self._use_container = use_container

    def build(self) -> Dict[str, str]:
        result = {}
        with self._cached_build_strategy, self._incremental_build_strategy:
            result.update(super().build())
        return result

    def build_single_function_definition(self, build_definition: FunctionBuildDefinition) -> Dict[str, str]:
        if self._is_incremental_build_supported(build_definition.runtime):
            LOG.debug(
                "Running incremental build for runtime %s for following resources (%s)",
                build_definition.runtime,
                build_definition.get_resource_full_paths(),
            )
            return self._incremental_build_strategy.build_single_function_definition(build_definition)

        LOG.debug(
            "Running incremental build for runtime %s for following resources (%s)",
            build_definition.runtime,
            build_definition.get_resource_full_paths(),
        )
        return self._cached_build_strategy.build_single_function_definition(build_definition)

    def build_single_layer_definition(self, layer_definition: LayerBuildDefinition) -> Dict[str, str]:
        if self._is_incremental_build_supported(layer_definition.build_method):
            LOG.debug(
                "Running incremental build for runtime %s for following resources (%s)",
                layer_definition.build_method,
                layer_definition.get_resource_full_paths(),
            )
            return self._incremental_build_strategy.build_single_layer_definition(layer_definition)

        LOG.debug(
            "Running cached build for runtime %s for following resources (%s)",
            layer_definition.build_method,
            layer_definition.get_resource_full_paths,
        )
        return self._cached_build_strategy.build_single_layer_definition(layer_definition)

    def build_single_microvm_image_definition(self, microvm_definition: MicrovmImageBuildDefinition) -> Dict[str, str]:
        return self._cached_build_strategy.build_single_microvm_image_definition(microvm_definition)

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        """
        After build is complete, this method cleans up redundant folders in cached directory as well as in dependencies
        directory. This also updates hashes of the functions and layers, if only single function or layer is been built.

        If SAM CLI switched to use only IncrementalBuildStrategy, contents of this method should be moved inside
        IncrementalBuildStrategy so that it will still continue to clean-up redundant folders.
        """
        if self._is_building_specific_resource:
            self._build_graph.update_definition_hash()
        else:
            self._build_graph.clean_redundant_definitions_and_update(not self._is_building_specific_resource)
            self._cached_build_strategy._clean_redundant_cached()
            self._incremental_build_strategy._clean_redundant_dependencies()

    def _is_incremental_build_supported(self, runtime: Optional[str]) -> bool:
        # incremental build doesn't support in container build
        if self._use_container:
            return False

        if not runtime:
            return False

        for supported_runtime_prefix in CachedOrIncrementalBuildStrategyWrapper.SUPPORTED_RUNTIME_PREFIXES:
            if runtime.startswith(supported_runtime_prefix):
                return True

        return False


class WorkspaceAwareBuildStrategy(BuildStrategy):
    """
    Wraps another build strategy to install nodejs dependencies once per npm workspace root.

    In an npm workspaces monorepo npm keeps ONE dependency tree, hoisted to the workspace root, and
    every member's install reconciles that whole tree. Building N functions from one monorepo with
    --build-in-source therefore reconciles the same tree N times. This strategy resolves each nodejs
    function's npm project root before any function builds, installs each distinct root once through
    aws-lambda-builders, and marks the grouped functions with download_dependencies=False - the same
    lever IncrementalBuildStrategy uses - so their builds link the artifacts to the tree that one
    install wrote.

    A function is grouped only when all of these hold, so anything else keeps today's per-function
    install:

    - Zip package type, nodejs runtime, npm or esbuild build method
    - npm resolves the function's project root OUTSIDE its own code directory, which is what
      distinguishes a workspace member from a standalone package
    - the shared install itself succeeded; a failed root leaves its functions untouched

    This strategy must wrap OUTSIDE ParallelBuildStrategy, whose _build_functions fires every
    definition into one AsyncContext: running the install first is the barrier that keeps parallel
    function builds from racing the shared tree. It is wired only for non-cached builds; --cached
    supplies dependencies from .aws-sam/deps and manages download_dependencies itself.
    """

    def __init__(
        self,
        build_graph: BuildGraph,
        delegate_build_strategy: BuildStrategy,
        base_dir: str,
        project_root_resolver: Callable[[str], Optional[str]],
        prepare_shared_project_function: Callable[[str, FunctionBuildDefinition], bool],
    ) -> None:
        """
        Parameters
        ----------
        project_root_resolver:
            Given a function's resolved code directory, returns npm's project root for it, or None
            when it cannot be resolved (npm missing, too-old aws-lambda-builders, non-npm project).
        prepare_shared_project_function:
            Runs the shared install for (project_root, one grouped build definition); returns True
            on success. Failures must be handled inside and reported with False.
        """
        super().__init__(build_graph)
        self._delegate_build_strategy = delegate_build_strategy
        self._base_dir = base_dir
        self._project_root_resolver = project_root_resolver
        self._prepare_shared_project_function = prepare_shared_project_function

    def build(self) -> Dict[str, str]:
        with self._delegate_build_strategy:
            return super().build()

    def _build_layers(self, build_graph: BuildGraph) -> Dict[str, str]:
        return self._delegate_build_strategy._build_layers(build_graph)

    def _build_functions(self, build_graph: BuildGraph) -> Dict[str, str]:
        self._prepare_shared_project_for_workspace_groups(build_graph)
        return self._delegate_build_strategy._build_functions(build_graph)

    def build_single_function_definition(self, build_definition: FunctionBuildDefinition) -> Dict[str, str]:
        return self._delegate_build_strategy.build_single_function_definition(build_definition)

    def build_single_layer_definition(self, layer_definition: LayerBuildDefinition) -> Dict[str, str]:
        return self._delegate_build_strategy.build_single_layer_definition(layer_definition)

    def _build_microvm_images(self, build_graph: BuildGraph) -> Dict[str, str]:
        return self._delegate_build_strategy._build_microvm_images(build_graph)

    def build_single_microvm_image_definition(self, microvm_definition: MicrovmImageBuildDefinition) -> Dict[str, str]:
        return self._delegate_build_strategy.build_single_microvm_image_definition(microvm_definition)

    def _prepare_shared_project_for_workspace_groups(self, build_graph: BuildGraph) -> None:
        groups: Dict[str, List[FunctionBuildDefinition]] = {}
        for build_definition in build_graph.get_function_build_definitions():
            project_root = self._workspace_root_for(build_definition)
            if project_root:
                groups.setdefault(project_root, []).append(build_definition)

        for project_root, build_definitions in groups.items():
            LOG.info(
                "Installing dependencies once for workspace root %s, shared by (%s)",
                project_root,
                ", ".join(definition.get_resource_full_paths() for definition in build_definitions),
            )
            if self._prepare_shared_project_function(project_root, build_definitions[0]):
                for build_definition in build_definitions:
                    build_definition.download_dependencies = False

    def _workspace_root_for(self, build_definition: FunctionBuildDefinition) -> Optional[str]:
        """
        The npm project root the function's install would write to, or None when the function is not
        a workspace member covered by this strategy.
        """
        if build_definition.packagetype != ZIP or not build_definition.codeuri:
            return None
        runtime = build_definition.runtime or ""
        if not runtime.startswith("nodejs"):
            return None
        # only the npm workflows install through the npm project tree; BuildMethod naming the
        # runtime is the template's way of spelling the default
        build_method = (build_definition.metadata or {}).get("BuildMethod")
        if build_method not in (None, "esbuild", runtime):
            return None

        code_dir = str(pathlib.Path(self._base_dir, build_definition.codeuri).resolve())
        project_root = self._project_root_resolver(code_dir)
        if not project_root:
            return None
        # npm answers with the directory itself for anything that is not a workspace member. normcase
        # because npm's stdout and this path are spelled independently, and on Windows two spellings
        # differing only in case - a drive letter included - name the same directory; reading those as
        # different roots would group a project that is not a workspace at all. No-op off Windows.
        if os.path.normcase(os.path.realpath(project_root)) == os.path.normcase(os.path.realpath(code_dir)):
            return None
        return project_root
