using VMTO.Domain.Aggregates.MigrationJob;
using VMTO.Domain.Enums;

namespace VMTO.Application.DTOs;

public sealed record JobStepDto(
    Guid Id,
    string Name,
    int Order,
    StepStatus Status,
    int Progress,
    int RetryCount,
    string? ErrorMessage)
{
    public static JobStepDto FromStep(JobStep step) =>
        new(step.Id, step.Name, step.Order, step.Status, step.Progress, step.RetryCount, step.ErrorMessage);
}
