# Setup Flow API Reference

The setup flow handles user interaction for device configuration and discovery.

## BaseSetupFlow

::: ucapi_framework.setup.BaseSetupFlow
    options:
      show_root_heading: true
      show_source: false
      members:
        - __init__
        - create_handler
        - handle_driver_setup
        - advanced_setup
        - get_additional_setup_actions
        - handle_setup_action
        - query_device
        - get_manual_entry_form
        - discover_devices
        - prepare_input_from_discovery
        - get_discovered_devices
        - get_device_id
        - get_device_name
        - format_discovered_device_label
        - get_discovered_devices_screen
        - get_additional_discovery_fields
        - extract_additional_setup_data
        - get_pre_discovery_screen
        - handle_pre_discovery_response
        - get_additional_configuration_screen
        - handle_additional_configuration_response
        - oauth_enabled
        - requires_oauth
        - oauth_reauthorization
        - prepare_oauth
        - continue_after_oauth
        - pending_device_config
        - enter_oauth
        - apply_oauth_configuration
        - oauth_session
        - oauth_result
        - oauth_error
        - get_oauth_result
        - start_oauth
        - close_oauth
        - restart_oauth
        - get_oauth_authorization_url
        - get_oauth_screen
        - handle_oauth_response
        - save_oauth_configuration

## SetupSteps

::: ucapi_framework.setup.SetupSteps
    options:
      show_root_heading: true
      show_source: false

## OAuth Callback Options

::: ucapi_framework.oauth.OAuthCallbackOptions

## OAuth Callback Session

::: ucapi_framework.oauth.OAuthCallbackSession

## OAuth Callback Result

::: ucapi_framework.oauth.OAuthCallbackResult

## OAuth Callback Error

::: ucapi_framework.oauth.OAuthCallbackError

## OAuth Token Manager

::: ucapi_framework.tokens.OAuthTokenManager

::: ucapi_framework.tokens.OAuthTokenError

::: ucapi_framework.tokens.OAuthTokenRefreshError

::: ucapi_framework.tokens.OAuthTokenPersistenceError

::: ucapi_framework.tokens.OAuthReauthorizationRequired
