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

// Stand-in for the installed programs in the upgrade rehearsal. It answers
// --version, and with --environment it writes what it inherited; otherwise it loads the library of its _internal folder, when there
// is one beside it, and stays alive for the number of seconds given.
using System;
using System.IO;
using System.Reflection;
using System.Threading;

internal static class Program
{
    private const string LibraryFolder = "_internal";
    private const string LibraryName = "runtime.dll";
    private const int DefaultSeconds = 60;
    private const string AbsentValue = "<absent>";

    private static readonly string[] SetupVariables =
    {
        "CORTEX_KB_PATH",
        "CORTEX_INDEX_MODE",
        "CORTEX_INDEX_SECTIONS",
        "CORTEX_SERVER_MODE",
    };

    private static int Main(string[] args)
    {
        if (args.Length == 1 && args[0] == "--version")
        {
            Console.WriteLine(Build.Version);
            return 0;
        }

        if (args.Length == 2 && args[0] == "--environment")
        {
            using (StreamWriter writer = new StreamWriter(args[1]))
            {
                foreach (string name in SetupVariables)
                {
                    string value = Environment.GetEnvironmentVariable(name);
                    writer.WriteLine(name + "=" + (value ?? AbsentValue));
                }
            }

            return 0;
        }

        string library = Path.Combine(
            AppDomain.CurrentDomain.BaseDirectory, LibraryFolder, LibraryName);
        if (File.Exists(library))
        {
            Assembly.LoadFrom(library);
        }

        int seconds = args.Length == 1 ? int.Parse(args[0]) : DefaultSeconds;
        Thread.Sleep(TimeSpan.FromSeconds(seconds));
        return 0;
    }
}
