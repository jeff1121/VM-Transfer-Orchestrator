using VMTO.Application.Commands.Jobs;
using VMTO.Application.DTOs;
using VMTO.Application.Ports.Repositories;
using VMTO.Shared;

namespace VMTO.Application.Commands.Handlers;

/// <summary>由遷移任務統一驗證並重試失敗步驟，回傳更新後的任務。</summary>
public sealed class RetryFailedStepsHandler : ICommandHandler<RetryFailedStepsCommand, JobDto>
{
    private readonly IJobRepository _jobRepository;

    public RetryFailedStepsHandler(IJobRepository jobRepository)
    {
        _jobRepository = jobRepository;
    }

    public async Task<Result<JobDto>> HandleAsync(RetryFailedStepsCommand command, CancellationToken ct = default)
    {
        var job = await _jobRepository.GetByIdAsync(command.JobId, ct);
        if (job is null)
            return Result<JobDto>.Failure(ErrorCodes.Job.NotFound, $"找不到遷移任務 {command.JobId}。");

        var result = job.RetryFailedSteps();
        if (!result.IsSuccess)
            return Result<JobDto>.Failure(result.ErrorCode!, result.ErrorMessage!);

        if (result.Value > 0)
            await _jobRepository.UpdateAsync(job, ct);

        return Result<JobDto>.Success(JobDto.FromJob(job));
    }
}
