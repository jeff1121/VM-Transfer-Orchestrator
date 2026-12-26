using System.Net;
using Hangfire.Annotations;
using Hangfire.Dashboard;
using VMTO.API.Auth;

namespace VMTO.API.Middleware;

/// <summary>只接受來自本機且已通過驗證的管理員，不採信用戶端提供的轉送標頭。</summary>
public sealed class LocalAdminDashboardAuthorizationFilter : IDashboardAuthorizationFilter
{
    public bool Authorize([NotNull] DashboardContext context)
    {
        var httpContext = context.GetHttpContext();
        var connection = httpContext.Connection;
        return connection.RemoteIpAddress is { } ip
            && (IPAddress.IsLoopback(ip) || ip.Equals(connection.LocalIpAddress))
            && httpContext.User.Identity?.IsAuthenticated == true
            && httpContext.User.IsInRole(Roles.Admin);
    }
}
