using Microsoft.AspNetCore.DataProtection;
using Microsoft.Extensions.Configuration;
using Microsoft.Extensions.DependencyInjection;
using VMTO.Application.Ports.Services;
using VMTO.Domain.ValueObjects;

namespace VMTO.Infrastructure.Tests;

public sealed class ConnectionEncryptionTests
{
    [Fact]
    public void RestoredKeysWorkAcrossReplicasAndRestarts()
    {
        var root = Directory.CreateTempSubdirectory("vmto-key-test-");
        try
        {
            var oldDirectory = root.CreateSubdirectory("legacy");
            var shared = root.CreateSubdirectory("shared");
            var saved = CreateLegacySecret(oldDirectory);

            // 只複製測試產生的金鑰，模擬將舊容器的完整金鑰組還原到共用磁碟區。
            var keys = oldDirectory.GetFiles("*.xml");
            Assert.NotEmpty(keys);
            foreach (var key in keys)
                key.CopyTo(Path.Combine(shared.FullName, key.Name));

            using var worker = CreateReplica(shared);
            var reader = worker.GetRequiredService<IEncryptionService>();
            Assert.Equal("legacy-fixture", reader.Decrypt(saved));

            using (var api = CreateReplica(shared))
            {
                saved = api.GetRequiredService<IEncryptionService>().Encrypt("current-fixture");
                Assert.Equal("current-fixture", reader.Decrypt(saved));
            }

            using var restarted = CreateReplica(shared);
            Assert.Equal("current-fixture", restarted.GetRequiredService<IEncryptionService>().Decrypt(saved));
        }
        finally
        {
            root.Delete(recursive: true);
        }
    }

    private static EncryptedSecret CreateLegacySecret(DirectoryInfo directory)
    {
        // 固定舊版的應用程式名稱與用途，避免新舊兩端同時改名讓相容性測試誤判。
        var services = new ServiceCollection();
        services.AddDataProtection().PersistKeysToFileSystem(directory).SetApplicationName("VMTO");
        using var provider = services.BuildServiceProvider();
        var protector = provider.GetRequiredService<IDataProtectionProvider>().CreateProtector("VMTO.ConnectionSecrets");
        return new EncryptedSecret(protector.Protect("legacy-fixture"), "VMTO.ConnectionSecrets");
    }

    private static ServiceProvider CreateReplica(DirectoryInfo directory)
    {
        var configuration = new ConfigurationBuilder().AddInMemoryCollection(new Dictionary<string, string?>
        {
            ["DataProtection:KeysPath"] = directory.FullName
        }).Build();
        return new ServiceCollection().AddConnectionEncryption(configuration).BuildServiceProvider();
    }
}
