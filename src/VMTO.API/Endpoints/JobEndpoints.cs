using VMTO.API.Auth;
using VMTO.API.Extensions;
using VMTO.Application.Commands;
using VMTO.Application.Commands.Jobs;
using VMTO.Application.DTOs;
using VMTO.Application.Ports.Repositories;
using VMTO.Domain.Aggregates.MigrationJob;
using VMTO.Domain.Enums;

namespace VMTO.API.Endpoints;

public static class JobEndpoints
{
    public static void MapJobEndpoints(this IEndpointRouteBuilder app)
    {
        var group = app.MapGroup("/api/jobs").WithTags("Jobs").RequireAuthorization();

        // 讀取操作 — 任何已認證使用者皆可存取
        group.MapGet("/", ListJobs);
        group.MapGet("/{id:guid}", GetJob);
        group.MapGet("/{id:guid}/progress", GetJobProgress);

        // 寫入操作 — 僅限 Admin 或 Operator，套用寫入速率限制
        group.MapPost("/", CreateJob).RequireAuthorization(policy =>
            policy.RequireRole(Roles.Admin, Roles.Operator)).RequireRateLimiting("write");
        group.MapPost("/{id:guid}/cancel", CancelJob).RequireAuthorization(policy =>
            policy.RequireRole(Roles.Admin, Roles.Operator)).RequireRateLimiting("write");
        group.MapPost("/{id:guid}/pause", PauseJob).RequireAuthorization(policy =>
            policy.RequireRole(Roles.Admin, Roles.Operator)).RequireRateLimiting("write");
        group.MapPost("/{id:guid}/resume", ResumeJob).RequireAuthorization(policy =>
            policy.RequireRole(Roles.Admin, Roles.Operator)).RequireRateLimiting("write");
        group.MapPost("/{id:guid}/retry", RetryFailedSteps).RequireAuthorization(policy =>
            policy.RequireRole(Roles.Admin, Roles.Operator)).RequireRateLimiting("write");
    }

    private static async Task<IResult> ListJobs(
        IJobRepository repo,
        int page = 1,
        int pageSize = 20,
        JobStatus? status = null,
        CancellationToken ct = default)
    {
        pageSize = Math.Min(pageSize, 100);
        var jobs = await repo.ListAsync(page, pageSize, status, ct);
        var total = await repo.CountAsync(status, ct);
        return Results.Ok(new { items = jobs.Select(JobDto.FromJob), total, page, pageSize });
    }

    private static async Task<IResult> GetJob(Guid id, IJobRepository repo, CancellationToken ct)
    {
        var job = await repo.GetByIdAsync(id, ct);
        if (job is null) return Results.NotFound();
        return Results.Ok(JobDto.FromJob(job));
    }

    private static async Task<IResult> CreateJob(
        CreateJobRequest request,
        ICommandHandler<CreateJobCommand, Guid> handler,
        IJobRepository repo,
        MassTransit.IPublishEndpoint publish,
        HttpContext http,
        CancellationToken ct)
    {
        var command = new CreateJobCommand(
            request.SourceConnectionId,
            request.TargetConnectionId,
            request.StorageTarget,
            request.Strategy,
            request.Options,
            request.VmId,
            request.DiskKeys);

        var result = await handler.HandleAsync(command, ct);
        if (!result.IsSuccess)
            return result.ToHttpResult(http);

        var job = await repo.GetByIdAsync(result.Value, ct);
        if (job is not null)
            await publish.Publish(VMTO.Application.Messages.JobStartedMessage.FromJob(job), ct);

        return Results.Created($"/api/jobs/{result.Value}", job is null ? new { id = result.Value } : JobDto.FromJob(job));
    }

    private static async Task<IResult> CancelJob(Guid id, IJobRepository repo, CancellationToken ct)
    {
        var job = await repo.GetByIdAsync(id, ct);
        if (job is null) return Results.NotFound();
        var result = job.RequestCancel();
        if (!result.IsSuccess) return Results.BadRequest(new { error = result.ErrorCode, message = result.ErrorMessage });
        await repo.UpdateAsync(job, ct);
        return Results.Ok(JobDto.FromJob(job));
    }

    private static async Task<IResult> PauseJob(Guid id, IJobRepository repo, CancellationToken ct)
    {
        var job = await repo.GetByIdAsync(id, ct);
        if (job is null) return Results.NotFound();
        var result = job.RequestPause();
        if (!result.IsSuccess) return Results.BadRequest(new { error = result.ErrorCode, message = result.ErrorMessage });
        await repo.UpdateAsync(job, ct);
        return Results.Ok(JobDto.FromJob(job));
    }

    private static async Task<IResult> ResumeJob(Guid id, IJobRepository repo, CancellationToken ct)
    {
        var job = await repo.GetByIdAsync(id, ct);
        if (job is null) return Results.NotFound();
        var result = job.RequestResume();
        if (!result.IsSuccess) return Results.BadRequest(new { error = result.ErrorCode, message = result.ErrorMessage });
        await repo.UpdateAsync(job, ct);
        return Results.Ok(JobDto.FromJob(job));
    }

    private static async Task<IResult> RetryFailedSteps(
        Guid id,
        ICommandHandler<RetryFailedStepsCommand, JobDto> handler,
        HttpContext context,
        CancellationToken ct)
    {
        var result = await handler.HandleAsync(new RetryFailedStepsCommand(id), ct);
        return result.ToHttpResult(context);
    }

    private static async Task<IResult> GetJobProgress(Guid id, IJobRepository repo, CancellationToken ct)
    {
        var job = await repo.GetByIdAsync(id, ct);
        if (job is null) return Results.NotFound();
        var progress = new JobProgressDto(
            job.Id,
            job.Status,
            job.Progress,
            job.Steps.Select(JobStepDto.FromStep).ToList());
        return Results.Ok(progress);
    }
}

public sealed record CreateJobRequest(
    Guid SourceConnectionId,
    Guid TargetConnectionId,
    Domain.ValueObjects.StorageTarget StorageTarget,
    MigrationStrategy Strategy,
    MigrationOptions Options,
    string VmId,
    IReadOnlyList<string>? DiskKeys = null);
