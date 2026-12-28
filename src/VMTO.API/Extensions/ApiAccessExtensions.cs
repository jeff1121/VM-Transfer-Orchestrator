using Hangfire;
using VMTO.API.Middleware;

namespace VMTO.API.Extensions;

public static class ApiAccessExtensions
{
    public static IServiceCollection AddVmtoCors(this IServiceCollection services, IConfiguration configuration)
    {
        var origins = configuration.GetSection("Cors:Origins").Get<string[]>() ?? ["http://localhost:5173"];
        return services.AddCors(options => options.AddDefaultPolicy(policy => policy
            .WithOrigins(origins)
            .AllowAnyHeader()
            .WithMethods(HttpMethods.Get, HttpMethods.Post, HttpMethods.Put, HttpMethods.Delete)
            .AllowCredentials()));
    }

    public static void MapDevelopmentDashboard(this WebApplication app)
    {
        // 非開發環境不註冊路由；開發環境還須同時滿足本機與管理員條件。
        if (!app.Environment.IsDevelopment())
            return;

        app.MapHangfireDashboard("/hangfire", new DashboardOptions
        {
            Authorization = [new LocalAdminDashboardAuthorizationFilter()]
        }).RequireAuthorization();
    }
}
