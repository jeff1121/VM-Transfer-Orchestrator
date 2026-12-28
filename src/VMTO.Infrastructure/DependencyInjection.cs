using Amazon.S3;
using Microsoft.AspNetCore.DataProtection;
using Microsoft.EntityFrameworkCore;
using Microsoft.Extensions.Configuration;
using Microsoft.Extensions.DependencyInjection;
using VMTO.Application.Ports.Repositories;
using VMTO.Application.Ports.Services;
using VMTO.Infrastructure.Clients;
using VMTO.Infrastructure.Factories;
using VMTO.Infrastructure.Jobs;
using VMTO.Infrastructure.Notifications;
using VMTO.Infrastructure.Ops;
using VMTO.Infrastructure.Persistence;
using VMTO.Infrastructure.Persistence.Repositories;
using VMTO.Infrastructure.Resilience;
using VMTO.Infrastructure.Security;
using VMTO.Infrastructure.Storage;
using VMTO.Infrastructure.Telemetry;

namespace VMTO.Infrastructure;

public static class DependencyInjection
{
    /// <summary>API 與 Worker 必須使用相同的應用程式名稱及持久化金鑰目錄。</summary>
    public static IServiceCollection AddConnectionEncryption(this IServiceCollection services, IConfiguration configuration)
    {
        var keysPath = configuration["DataProtection:KeysPath"] ?? "/app/keys";
        services.AddDataProtection()
            .PersistKeysToFileSystem(new DirectoryInfo(keysPath))
            .SetApplicationName("VMTO");
        return services.AddSingleton<IEncryptionService, DataProtectionEncryptionService>();
    }

    public static IServiceCollection AddInfrastructure(this IServiceCollection services, IConfiguration configuration)
    {
        services.Configure<RetryPolicyOptions>(configuration.GetSection("Resilience:Retry"));
        services.Configure<ChaosOptions>(configuration.GetSection("Chaos"));
        services.Configure<OpsAutomationOptions>(configuration.GetSection("Ops"));
        services.AddSingleton<IChaosPolicy, ChaosPolicy>();
        services.AddSingleton<IOpsSnapshotStore, OpsSnapshotStore>();
        services.AddSingleton<IErrorClassifier, ErrorClassifier>();

        // EF Core + PostgreSQL
        var connectionString = configuration.GetConnectionString("PostgreSQL")
            ?? configuration.GetConnectionString("DefaultConnection")
            ?? throw new InvalidOperationException("PostgreSQL connection string is required.");

        services.AddDbContext<AppDbContext>(options =>
        {
            options.UseNpgsql(connectionString);
            options.ConfigureWarnings(w => w.Ignore(Microsoft.EntityFrameworkCore.Diagnostics.RelationalEventId.PendingModelChangesWarning));
        });

        // Repositories
        services.AddScoped<IJobRepository, JobRepository>();
        services.AddScoped<IConnectionRepository, ConnectionRepository>();
        services.AddScoped<IArtifactRepository, ArtifactRepository>();
        services.AddScoped<ILicenseRepository, LicenseRepository>();

        // Storage
        var s3Endpoint = configuration["Storage:S3:Endpoint"];
        if (!string.IsNullOrEmpty(s3Endpoint))
        {
            services.AddSingleton<IAmazonS3>(sp =>
            {
                var s3Config = new AmazonS3Config { ServiceURL = s3Endpoint, ForcePathStyle = true };
                var accessKey = configuration["Storage:S3:AccessKey"]
                    ?? throw new InvalidOperationException("Storage:S3:AccessKey is required when S3 endpoint is configured.");
                var secretKey = configuration["Storage:S3:SecretKey"]
                    ?? throw new InvalidOperationException("Storage:S3:SecretKey is required when S3 endpoint is configured.");
                return new AmazonS3Client(accessKey, secretKey, s3Config);
            });
        }

        services.AddScoped<StorageAdapterFactory>();

        services.AddConnectionEncryption(configuration);
        services.AddScoped<ILicenseService, LicenseService>();

        // Notifications (SignalR)
        services.AddSignalR();
        services.AddScoped<INotificationService, SignalRNotificationService>();

        services.AddScoped<CircuitBreakerNotifier>();
        services.AddScoped<SelfHealingService>();
        services.AddScoped<ArtifactCleanupJob>();
        services.AddScoped<DailyReportJob>();
        services.AddScoped<StorageUsageJob>();
        services.AddScoped<HealthReportJob>();
        services.AddScoped<DatabaseBackupJob>();

        // Hypervisor clients & Provider Factories
        var useMocks = configuration.GetValue<bool>("UseMockClients");
        if (useMocks)
        {
            services.AddSingleton<IVSphereClient, MockVSphereClient>();
            services.AddSingleton<IPveClient, MockPveClient>();
            services.AddSingleton<IHyperVClient, MockHyperVClient>();
        }
        else
        {
            services.AddHttpClient<IVSphereClient, VSphereClient>();
            services.AddHttpClient<IPveClient, PveClient>();
            services.AddHttpClient<IHyperVClient, HyperVClient>();
        }

        services.AddScoped<ISourcePlatformProviderFactory, SourcePlatformProviderFactory>();
        services.AddScoped<ITargetPlatformProviderFactory, TargetPlatformProviderFactory>();
        services.AddScoped<IPlatformAdapterRegistry, PlatformAdapterRegistry>();

        // Qemu-img
        services.AddSingleton<IQemuImgService, QemuImgService>();

        // Audit logging
        services.AddScoped<IAuditLogService, AuditLogService>();

        // Telemetry, logging, health checks
        services.AddVmtoTelemetry(configuration);

        return services;
    }
}
