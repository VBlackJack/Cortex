// Copyright 2026 Julien Bombled
//
// Licensed under the Apache License, Version 2.0 (the "License");
// you may not use this file except in compliance with the License.
// You may obtain a copy of the License at
//
//     http://www.apache.org/licenses/LICENSE-2.0
//
// Unless required by applicable law or agreed to in writing, software
// distributed under the License is distributed on an "AS IS" BASIS,
// WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
// See the License for the specific language governing permissions and
// limitations under the License.

// Stand-in for cortex setup: prints lines in UTF-8, leaves a child process that
// holds its output open, and exits with the code it was given.

using System;
using System.Diagnostics;
using System.IO;
using System.Reflection;
using System.Text;
using System.Threading;

internal static class SetupOutput
{
    private const int ChildLifetimeMs = 60000;

    private static int Main(string[] args)
    {
        if (args[0] == "child")
        {
            // Proves that this process really holds the output of its parent.
            Write(Console.OpenStandardOutput(), "child: holds the output");
            File.WriteAllText(args[1], Process.GetCurrentProcess().Id.ToString());
            Thread.Sleep(ChildLifetimeMs);
            return 0;
        }

        Write(Console.OpenStandardOutput(),
            "[OK] previous config and generated index reset (model payload kept)",
            "[FAIL] vscode: acc\u00e8s refus\u00e9 \u00e0 C:\\Users\\Zo\u00e9",
            "[SKIP not installed] cursor: client not installed",
            "[WARN] " + new string('x', 400) + " fin \u00e9t\u00e9");
        Write(Console.OpenStandardError(), "journal: d\u00e9j\u00e0 vu");

        ProcessStartInfo child = new ProcessStartInfo(
            Assembly.GetExecutingAssembly().Location, "child \"" + args[1] + "\"");
        // Without the shell the child inherits every handle, the output included.
        child.UseShellExecute = false;
        Process.Start(child);
        while (!File.Exists(args[1]))
        {
            Thread.Sleep(50);
        }

        return int.Parse(args[0]);
    }

    private static void Write(Stream stream, params string[] lines)
    {
        byte[] bytes = new UTF8Encoding(false).GetBytes(string.Join("\r\n", lines) + "\r\n");
        stream.Write(bytes, 0, bytes.Length);
        stream.Flush();
    }
}
