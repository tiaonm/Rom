// 固定运行时及测试副本持有只读共享句柄，执行期间不允许替换、写入或删除文件。
using System;
using System.Collections.Generic;
using System.IO;
using System.Security.Cryptography;
using System.Text;

internal sealed class RuntimeFiles : IDisposable {
    private readonly List<FileStream> streams = new List<FileStream>();
    internal static string Hex(byte[] bytes) { return BitConverter.ToString(bytes).Replace("-", "").ToLowerInvariant(); }
    private static void Collect(string root, List<string> files) {
        foreach (var path in Directory.GetFileSystemEntries(root)) {
            var attributes = File.GetAttributes(path);
            if ((attributes & FileAttributes.ReparsePoint) != 0) throw new InvalidOperationException();
            if ((attributes & FileAttributes.Directory) != 0) Collect(path, files);
            else files.Add(path);
            if (files.Count > 128) throw new InvalidOperationException();
        }
    }
    internal string Pin(string root, bool runtime) {
        var files = new List<string>(); Collect(root, files); files.Sort(StringComparer.Ordinal);
        if (files.Count < 1 || (!runtime && files.Count > 32)) throw new InvalidOperationException();
        var tree = new StringBuilder(); long total = 0;
        using (var sha = SHA256.Create()) {
            foreach (string path in files) {
                if (!runtime && Path.GetExtension(path) != ".py") throw new InvalidOperationException();
                var file = new FileStream(path, FileMode.Open, FileAccess.Read, FileShare.Read);
                streams.Add(file); total += file.Length;
                if (total > (runtime ? 134217728 : 2097152)) throw new InvalidOperationException();
                string name = path.Substring(root.Length + 1).Replace('\\', '/');
                if (name != "runtime-lock.json")
                    tree.Append(name).Append('\t').Append(Hex(sha.ComputeHash(file))).Append('\n');
            }
            return Hex(sha.ComputeHash(Encoding.UTF8.GetBytes(tree.ToString())));
        }
    }
    public void Dispose() { foreach (var file in streams) file.Dispose(); }
}
