using System.Net;
using System.Security.Claims;
using System.Text.Json;
using Microsoft.AspNetCore.Builder;
using Microsoft.AspNetCore.TestHost;
using Microsoft.Extensions.DependencyInjection;
using Microsoft.Extensions.Hosting;
using NSubstitute;
using VMTO.API.Auth;
using VMTO.API.Endpoints;
using VMTO.API.Extensions;
using VMTO.API.Middleware;
using VMTO.Application;
using VMTO.Application.Ports.Repositories;
using VMTO.Domain.Aggregates.Artifact;
using VMTO.Domain.Aggregates.MigrationJob;
using VMTO.Domain.Enums;
using VMTO.Domain.ValueObjects;
using VMTO.Shared;

namespace VMTO.API.Tests;

/// <summary>使用記憶體內的 HTTP 管線與測試身分，不啟動資料庫、訊息佇列或外部連線。</summary>
public sealed class ApiContractTests : IAsyncLifetime
{
    private const string ClientOrigin = "https://console.example.test";
    private readonly IJobRepository _jobs = Substitute.For<IJobRepository>();
    private readonly IArtifactRepository _artifacts = Substitute.For<IArtifactRepository>();
    private readonly WebApplication _app;
    private HttpClient _client = null!;

    public ApiContractTests()
    {
        var builder = WebApplication.CreateBuilder(new WebApplicationOptions { EnvironmentName = Environments.Production });
        builder.WebHost.UseTestServer();
        builder.Configuration["Cors:Origins:0"] = ClientOrigin;
        builder.Services.AddVmtoCors(builder.Configuration);
        builder.Services.AddAuthorization();
        builder.Services.AddApplication();
        builder.Services.AddSingleton(_jobs);
        builder.Services.AddSingleton(_artifacts);
        builder.Services.AddSingleton(Substitute.For<MassTransit.IPublishEndpoint>());

        _app = builder.Build();
        _app.UseRouting();
        _app.UseCors();
        _app.UseMiddleware<CorrelationIdMiddleware>();
        _app.Use((context, next) =>
        {
            context.User = new ClaimsPrincipal(new ClaimsIdentity([new Claim(ClaimTypes.Role, Roles.Operator)], "Test"));
            return next(context);
        });
        _app.UseAuthorization();
        _app.MapJobEndpoints();
        _app.MapArtifactEndpoints();
    }

    public async Task InitializeAsync()
    {
        await _app.StartAsync();
        _client = _app.GetTestClient();
        _client.DefaultRequestHeaders.Add("X-Correlation-Id", "fixture-request");
    }

    public async Task DisposeAsync()
    {
        _client?.Dispose();
        await _app.DisposeAsync();
    }

    [Theory]
    [InlineData(true)]
    [InlineData(false)]
    public async Task RetryReturnsJobAndOnlyPersistsChanges(bool failed)
    {
        var job = CreateJob(maxRetries: 1);
        if (failed)
        {
            job.Steps[0].Start();
            job.Steps[0].Fail("測試錯誤");
        }

        using var response = await _client.PostAsync($"/api/jobs/{job.Id}/retry", null);
        Assert.Equal(HttpStatusCode.OK, response.StatusCode);
        using var body = JsonDocument.Parse(await response.Content.ReadAsStringAsync());
        var id = body.RootElement.GetProperty("correlationId").GetString();
        Assert.Equal(job.CorrelationId.Value, id);
        Assert.True(Guid.TryParseExact(id, "N", out _));
        Assert.Equal(job.Id, body.RootElement.GetProperty("id").GetGuid());
        Assert.Equal(failed ? 1 : 0, body.RootElement.GetProperty("steps")[0].GetProperty("retryCount").GetInt32());
        await _jobs.Received(failed ? 1 : 0).UpdateAsync(job, Arg.Any<CancellationToken>());
    }

    [Theory]
    [InlineData(false, HttpStatusCode.NotFound, ErrorCodes.Job.NotFound)]
    [InlineData(true, HttpStatusCode.Conflict, ErrorCodes.Job.InvalidTransition)]
    public async Task RetryFailurePreservesRequestIdAndDoesNotWrite(bool exists, HttpStatusCode status, string code)
    {
        var id = Guid.NewGuid();
        if (exists)
        {
            var job = CreateJob(maxRetries: 0);
            id = job.Id;
            job.Steps[0].Start();
            job.Steps[0].Fail("測試錯誤");
        }

        using var response = await _client.PostAsync($"/api/jobs/{id}/retry", null);
        Assert.Equal(status, response.StatusCode);
        using var body = JsonDocument.Parse(await response.Content.ReadAsStringAsync());
        Assert.Equal(code, body.RootElement.GetProperty("code").GetString());
        Assert.Equal("fixture-request", body.RootElement.GetProperty("correlationId").GetString());
        await _jobs.DidNotReceive().UpdateAsync(Arg.Any<MigrationJob>(), Arg.Any<CancellationToken>());
    }

    [Fact]
    public async Task ArtifactResponseContainsOnlyPublicFields()
    {
        var jobId = Guid.NewGuid();
        var artifact = new Artifact(jobId, "disk.raw", ArtifactFormat.Raw, new Checksum("SHA256", "abc123"),
            512, "s3://internal-fixture/disk.raw");
        _artifacts.ListByJobIdAsync(jobId, Arg.Any<CancellationToken>()).Returns(new List<Artifact> { artifact });

        using var response = await _client.GetAsync($"/api/artifacts?jobId={jobId}");
        Assert.Equal(HttpStatusCode.OK, response.StatusCode);
        using var body = JsonDocument.Parse(await response.Content.ReadAsStringAsync());
        var item = Assert.Single(body.RootElement.EnumerateArray());
        string[] expected = ["checksumAlgorithm", "checksumValue", "createdAt", "fileName", "format", "id", "sizeBytes"];
        Assert.Equal(expected, item.EnumerateObject().Select(p => p.Name).Order(StringComparer.Ordinal));
        Assert.DoesNotContain(artifact.StorageUri, item.GetRawText(), StringComparison.Ordinal);
    }

    [Theory]
    [InlineData(ClientOrigin, "POST", true)]
    [InlineData(ClientOrigin, "PATCH", false)]
    [InlineData("https://other.example.test", "POST", false)]
    public async Task PreflightOnlyAllowsConfiguredOriginsAndMethods(string origin, string method, bool expected)
    {
        using var request = new HttpRequestMessage(HttpMethod.Options, $"/api/jobs/{Guid.NewGuid()}/retry");
        request.Headers.Add("Origin", origin);
        request.Headers.Add("Access-Control-Request-Method", method);
        using var response = await _client.SendAsync(request);
        Assert.Equal(HttpStatusCode.NoContent, response.StatusCode);
        var permitted = response.Headers.TryGetValues("Access-Control-Allow-Origin", out var origins)
            && origins.Contains(origin, StringComparer.Ordinal)
            && response.Headers.TryGetValues("Access-Control-Allow-Methods", out var methods)
            && methods.SelectMany(value => value.Split(',', StringSplitOptions.TrimEntries)).Contains(method, StringComparer.Ordinal);
        Assert.Equal(expected, permitted);
    }

    private MigrationJob CreateJob(int maxRetries)
    {
        var job = new MigrationJob(Guid.NewGuid(), Guid.NewGuid(),
            new StorageTarget(StorageType.S3, "https://storage.example.test", "fixture"),
            MigrationStrategy.FullCopy, new MigrationOptions(ArtifactFormat.Raw, true, maxRetries));
        job.AddStep(MigrationStepKind.ExportDisk, 1);
        _jobs.GetByIdAsync(job.Id, Arg.Any<CancellationToken>()).Returns(job);
        return job;
    }
}
