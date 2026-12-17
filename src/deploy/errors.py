import re

from .credentials import hide_credentials


class DeployError(Exception):
    """Base deploy error. Its message never shows a password or token in an address."""

    # Scripts rely on this name, which --json prints. It follows the name of the class.
    error_type = "deploy"

    def __init_subclass__(cls) -> None:
        super().__init_subclass__()
        words = re.findall("[A-Z][a-z]*", cls.__name__.removesuffix("Error"))
        cls.error_type = "_".join(words).lower()

    def __init__(self, message: str = "") -> None:
        super().__init__(hide_credentials(message))


class ApacheConfigError(DeployError):
    """Raised when Apache refuses a new configuration. The previous files are back then."""

    def __init__(self, message: str, *, notice: str, details: dict[str, object]) -> None:
        super().__init__(message)
        # What a person has to know and do, and the same for scripts.
        self.notice = notice
        self.details = details


class ApacheStartError(ApacheConfigError):
    """Raised when Apache did not start after a change. The previous files are back then."""


class ApacheBusyError(DeployError):
    """Raised when another deploy command does not finish its change of Apache."""


class ProjectNotFoundError(DeployError):
    """Raised when a project definition does not exist."""


class ProjectValidationError(DeployError):
    """Raised when a project definition is invalid."""


class SettingsError(DeployError):
    """Raised when the settings of this server are missing or cannot be used."""


class CommandExecutionError(DeployError):
    """Raised when a subprocess command fails."""


class MissingProgramError(CommandExecutionError):
    """Raised when a program is not installed or not found."""


class OutputLimitError(CommandExecutionError):
    """Raised when a subprocess wrote too much or took too long."""


class SiteFileError(DeployError):
    """Raised when a file in a site's checkout cannot be used."""


class FileContentError(DeployError):
    """Raised when a file does not contain what it should."""


class RootRequiredError(DeployError):
    """Raised when a command would fail halfway without the rights of root."""


class AddressLookupError(DeployError):
    """Raised when the external address of this server cannot be found out."""


class ExportError(DeployError):
    """Raised when export cannot write its files safely."""


class CreatePreflightError(DeployError):
    """Raised when a create operation is not safe to start."""


class AdoptPreflightError(DeployError):
    """Raised when an adopt operation cannot safely attach to existing state."""


class SiteClashError(DeployError):
    """Raised when a site would take a name, port or account from another one."""


class ServiceUnitError(DeployError):
    """Raised when a systemd unit does not belong to the site that names it."""


class BackupError(DeployError):
    """Raised when the data of a site cannot be saved before it is removed."""


class UpdatePreflightError(DeployError):
    """Raised when an update operation requires manual inspection/intervention."""


class SourceRepositoryError(DeployError):
    """Raised when the operator's local source repository cannot be deployed."""


class ImportPreflightError(DeployError):
    """Raised when an import operation cannot safely replace project metadata."""
