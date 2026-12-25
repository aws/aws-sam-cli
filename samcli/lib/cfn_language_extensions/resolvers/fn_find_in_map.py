"""
Fn::FindInMap intrinsic function resolver.

This module provides the resolver for the CloudFormation Fn::FindInMap intrinsic
function, which looks up values in the Mappings section of a template.

The resolver supports the AWS::LanguageExtensions enhancement that allows
specifying a DefaultValue to return when the map lookup fails.

"""

from typing import Any, Dict

from samcli.lib.cfn_language_extensions.exceptions import InvalidTemplateException
from samcli.lib.cfn_language_extensions.models import ResolutionMode
from samcli.lib.cfn_language_extensions.resolvers.base import IntrinsicFunctionResolver
from samcli.lib.cfn_language_extensions.utils import is_unresolved_param_or_pseudo_ref


def _kept_call_text(key: Any) -> Any:
    """Return a kept ``Fn::Sub`` call as its text with the ``${!...}`` escapes removed, a kept ``Fn::Join``
    call as its repr, or *key* unchanged. Neither text matches a real map key."""
    if isinstance(key, dict) and len(key) == 1 and "Fn::Join" in key:
        return str(key)
    if not (isinstance(key, dict) and len(key) == 1 and "Fn::Sub" in key):
        return key
    body = key["Fn::Sub"]
    text = body[0] if isinstance(body, list) and body else body
    return text.replace("${!", "${") if isinstance(text, str) else key


class FnFindInMapResolver(IntrinsicFunctionResolver):
    """
    Resolves Fn::FindInMap intrinsic function with optional DefaultValue support.

    Fn::FindInMap returns the value corresponding to keys in a two-level map
    declared in the Mappings section of a template.

    Standard format:
        {"Fn::FindInMap": [MapName, TopLevelKey, SecondLevelKey]}

    With DefaultValue (AWS::LanguageExtensions):
        {"Fn::FindInMap": [MapName, TopLevelKey, SecondLevelKey, {"DefaultValue": value}]}

    The resolver:
    - Resolves any nested intrinsic functions in the keys before lookup
    - Performs the map lookup with resolved keys
    - Returns the DefaultValue if provided and lookup fails
    - Raises InvalidTemplateException if lookup fails without DefaultValue

    Attributes:
        FUNCTION_NAMES: List containing "Fn::FindInMap"

    Raises:
        InvalidTemplateException: If the layout is incorrect or lookup fails
                                  without a DefaultValue.
    """

    FUNCTION_NAMES = ["Fn::FindInMap"]

    _MIN_ARGS = 3
    _ARGS_WITH_DEFAULT = 4

    def resolve(self, value: Dict[str, Any]) -> Any:
        """
        Resolve the Fn::FindInMap intrinsic function.

        This method extracts the arguments from the Fn::FindInMap function,
        resolves any nested intrinsic functions in the keys, performs the
        map lookup, and returns the result or DefaultValue.

        Args:
            value: A dictionary representing the Fn::FindInMap intrinsic function.
                   E.g., {"Fn::FindInMap": ["MapName", "TopKey", "SecondKey"]} or
                   {"Fn::FindInMap": ["MapName", "TopKey", "SecondKey",
                                      {"DefaultValue": "fallback"}]}

        Returns:
            The value from the Mappings section, or the DefaultValue if provided
            and the lookup fails.

        Raises:
            InvalidTemplateException: If the layout is incorrect (not a list,
                                      fewer than 3 elements) or if the lookup
                                      fails without a DefaultValue.

        """
        # Extract the arguments from the intrinsic function
        args = self.get_function_args(value)

        # Validate basic layout - must be a list with at least 3 elements
        if not isinstance(args, list) or len(args) < self._MIN_ARGS:
            raise InvalidTemplateException("Fn::FindInMap layout is incorrect")

        # Extract the map name, top-level key, and second-level key
        map_name_arg = args[0]
        top_key_arg = args[1]
        second_key_arg = args[2]

        # Resolve any nested intrinsic functions in the keys
        # This handles cases like {"Fn::FindInMap": [{"Ref": "MapParam"}, ...]}
        if self.parent is not None:
            map_name = self.parent.resolve_value(map_name_arg)
            top_key = self.parent.resolve_value(top_key_arg)
            second_key = self.parent.resolve_value(second_key_arg)
            # In PARTIAL mode, Fn::Sub and Fn::Join keep their call when a value is a resource or resource attribute.
            # As a key, it is looked up by its text, as before the call was kept: the lookup then falls
            # back to the DefaultValue (Kotlin compatibility case fnFindInMapWithUnsupportedFunctionFnSub)
            map_name, top_key, second_key = (_kept_call_text(key) for key in (map_name, top_key, second_key))
        else:
            # If no parent resolver, use args as-is (for testing)
            map_name = map_name_arg
            top_key = top_key_arg
            second_key = second_key_arg

        # In PARTIAL mode, if a key didn't resolve to a string but did resolve
        # to a deferred parameter/pseudo-parameter Ref (Ref to a declared
        # parameter without a default value and no override, or to a
        # pseudo-parameter without a provided value), preserve the call so
        # CloudFormation can resolve it at deploy time. See GitHub issue #9004.
        # Resource refs and other intrinsics (Fn::GetAtt, etc.) continue to
        # raise because they can't be resolved by the template-time
        # Fn::FindInMap function at any stage — matching Kotlin compat.
        keys = (map_name, top_key, second_key)
        if not all(isinstance(k, str) for k in keys):
            if self.context.resolution_mode == ResolutionMode.PARTIAL and all(
                isinstance(k, str) or is_unresolved_param_or_pseudo_ref(k, self.context) for k in keys
            ):
                preserved = [map_name, top_key, second_key]
                if len(args) >= self._ARGS_WITH_DEFAULT:
                    preserved.append(args[3])
                return {"Fn::FindInMap": preserved}
            raise InvalidTemplateException("Fn::FindInMap layout is incorrect")

        # Check for DefaultValue option (4th argument)
        default_value: Any = None
        has_default = False
        if len(args) >= self._ARGS_WITH_DEFAULT:
            options = args[3]
            if isinstance(options, dict) and "DefaultValue" in options:
                has_default = True
                default_value = options["DefaultValue"]
            elif options is not None and not isinstance(options, dict):
                # If 4th argument exists and is not a dict, it's invalid
                raise InvalidTemplateException("Fn::FindInMap layout is incorrect")
            # If 4th argument is a dict without DefaultValue, treat as no default

        # Get the Mappings section from the parsed template
        mappings = self._get_mappings()

        # Perform the lookup
        try:
            # Check if map exists
            if map_name not in mappings:
                if has_default:
                    return self._resolve_default_value(default_value)
                raise InvalidTemplateException(f"Fn::FindInMap cannot find map '{map_name}' in Mappings")

            map_data = mappings[map_name]

            # Check if top-level key exists
            if not isinstance(map_data, dict) or top_key not in map_data:
                if has_default:
                    return self._resolve_default_value(default_value)
                raise InvalidTemplateException(f"Fn::FindInMap cannot find key '{top_key}' in map '{map_name}'")

            top_level_data = map_data[top_key]

            # Check if second-level key exists
            if not isinstance(top_level_data, dict) or second_key not in top_level_data:
                if has_default:
                    return self._resolve_default_value(default_value)
                raise InvalidTemplateException(
                    f"Fn::FindInMap cannot find key '{second_key}' in " f"map '{map_name}' under key '{top_key}'"
                )

            # Get the found value
            result = top_level_data[second_key]

            # Treat null values as "not found" - Kotlin behavior
            if result is None:
                if has_default:
                    return self._resolve_default_value(default_value)
                # Get resource type from context for error message
                resource_type = self._get_current_resource_type()
                raise InvalidTemplateException(
                    f"Mappings not found in template for key /{top_key}/{second_key} on resourceType {resource_type}"
                )

            return result

        except InvalidTemplateException:
            # Re-raise InvalidTemplateException as-is
            raise
        except Exception as e:
            # Wrap any other exceptions
            if has_default:
                return self._resolve_default_value(default_value)
            raise InvalidTemplateException(f"Fn::FindInMap lookup failed: {e}") from e

    def _get_mappings(self) -> Dict[str, Any]:
        """
        Get the Mappings section from the template context.

        Returns:
            The Mappings dictionary from the parsed template, or an empty
            dictionary if no parsed template or mappings are available.
        """
        if self.context.parsed_template is not None:
            return self.context.parsed_template.mappings or {}

        # Fallback to fragment if parsed_template not available
        mappings = self.context.fragment.get("Mappings", {})
        return mappings if isinstance(mappings, dict) else {}

    def _resolve_default_value(self, default_value: Any) -> Any:
        """
        Resolve the default value, handling any nested intrinsic functions.

        Args:
            default_value: The default value to resolve.

        Returns:
            The resolved default value.
        """
        if self.parent is not None:
            return self.parent.resolve_value(default_value)
        return default_value

    def _get_current_resource_type(self) -> str:
        """
        Get the resource type from the current context.

        This is used for error messages to match Kotlin behavior.

        Returns:
            The resource type string, or "Unknown" if not available.
        """
        # Try to get from fragment's Resources section
        fragment = self.context.fragment
        if "Resources" in fragment and isinstance(fragment["Resources"], dict):
            # Return the first resource type found (best effort)
            for resource in fragment["Resources"].values():
                if isinstance(resource, dict) and "Type" in resource:
                    return str(resource["Type"])
        return "Unknown"
