using System.Net;
using System.Security.Claims;
using Hangfire;
using Hangfire.Dashboard;
using Microsoft.AspNetCore.Authorization;
using Microsoft.AspNetCore.Builder;
using Microsoft.AspNetCore.Http;
using Microsoft.AspNetCore.Routing;
using Microsoft.Extensions.DependencyInjection;
using NSubstitute;
using VMTO.API.Auth;
using VMTO.API.Extensions;
using VMTO.API.Middleware;

namespace VMTO.API.Tests;

public sealed class DashboardAuthorizationTests
{
    [Theory]
    [InlineData("Development", true)]
    [InlineData("Production", false)]
    [InlineData("Staging", false)]
    public async Task OnlyDevelopmentRegistersAuthenticatedDashboard(string environment, bool expected)
    {
        var builder = WebApplication.CreateBuilder(new WebApplicationOptions { EnvironmentName = environment });
        builder.Services.AddAuthorization();
        builder.Services.AddSingleton(Substitute.For<JobStorage>());
        builder.Services.AddHangfire(_ => { });
        await using var app = builder.Build();
        app.MapDevelopmentDashboard();

        var routes = ((IEndpointRouteBuilder)app).DataSources.SelectMany(source => source.Endpoints)
            .OfType<RouteEndpoint>()
            .Where(endpoint => endpoint.RoutePattern.RawText?.StartsWith("/hangfire", StringComparison.Ordinal) == true);
        if (expected)
            Assert.NotNull(Assert.Single(routes).Metadata.GetMetadata<IAuthorizeData>());
        else
            Assert.Empty(routes);
    }

    [Theory]
    [InlineData("127.0.0.1", Roles.Admin, true, true)]
    [InlineData("::1", Roles.Admin, true, true)]
    [InlineData("192.0.2.1", Roles.Admin, true, true)]
    [InlineData("192.0.2.2", Roles.Admin, true, false)]
    [InlineData(null, Roles.Admin, true, false)]
    [InlineData("127.0.0.1", Roles.Admin, false, false)]
    [InlineData("127.0.0.1", Roles.Operator, true, false)]
    [InlineData("127.0.0.1", Roles.Viewer, true, false)]
    public void OnlyAuthenticatedLocalAdminsCanAccessDashboard(
        string? remoteAddress, string role, bool authenticated, bool expected)
    {
        // Hangfire 建立儀表板內容時會向請求服務查詢防偽權杖服務。
        var http = new DefaultHttpContext { RequestServices = Substitute.For<IServiceProvider>() };
        http.Connection.LocalIpAddress = IPAddress.Parse("192.0.2.1");
        http.Connection.RemoteIpAddress = remoteAddress is null ? null : IPAddress.Parse(remoteAddress);
        http.User = new ClaimsPrincipal(new ClaimsIdentity(
            [new Claim(ClaimTypes.Role, role)], authenticated ? "Test" : null));
        var context = new AspNetCoreDashboardContext(Substitute.For<JobStorage>(), new DashboardOptions(), http);

        var allowed = new LocalAdminDashboardAuthorizationFilter().Authorize(context);

        Assert.Equal(expected, allowed);
    }
}
