class DeployError(Exception):
    """Base deploy error."""


class ProjectNotFoundError(DeployError):
    """Raised when a project definition does not exist."""


class ProjectValidationError(DeployError):
    """Raised when a project definition is invalid."""


class CommandExecutionError(DeployError):
    """Raised when a subprocess command fails."""


class OutputLimitError(CommandExecutionError):
    """Raised when a subprocess wrote too much or took too long."""


class SiteFileError(DeployError):
    """Raised when a file in a site's checkout cannot be used."""


class CreatePreflightError(DeployError):
    """Raised when a create operation is not safe to start."""


class AdoptPreflightError(DeployError):
    """Raised when an adopt operation cannot safely attach to existing state."""


class ServiceUnitError(DeployError):
    """Raised when a systemd unit does not belong to the site that names it."""


class UpdatePreflightError(DeployError):
    """Raised when an update operation requires manual inspection/intervention."""


class SourceRepositoryError(DeployError):
    """Raised when the operator's local source repository cannot be deployed."""


class ImportPreflightError(DeployError):
    """Raised when an import operation cannot safely replace project metadata."""
