using VMTO.API.Extensions;
using VMTO.Application.DTOs;
using VMTO.Application.Queries;
using VMTO.Application.Queries.Artifacts;

namespace VMTO.API.Endpoints;

public static class ArtifactEndpoints
{
    public static void MapArtifactEndpoints(this IEndpointRouteBuilder app)
    {
        var group = app.MapGroup("/api/artifacts").WithTags("Artifacts").RequireAuthorization();

        group.MapGet("/", ListArtifacts);
    }

    private static async Task<IResult> ListArtifacts(
        IQueryHandler<GetArtifactsQuery, IReadOnlyList<ArtifactDto>> handler,
        Guid jobId,
        HttpContext context,
        CancellationToken ct)
    {
        var result = await handler.HandleAsync(new GetArtifactsQuery(jobId), ct);
        return result.ToHttpResult(context);
    }
}
