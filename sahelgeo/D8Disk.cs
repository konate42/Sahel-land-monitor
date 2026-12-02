using System;
using System.IO;
using System.IO.MemoryMappedFiles;

internal static unsafe class D8Disk
{
    private const short Missing = -32768;
    private static readonly int[] Dy = {0,1,1,1,0,-1,-1,-1};
    private static readonly int[] Dx = {1,1,0,-1,-1,-1,0,1};
    private static readonly double Diagonal = Math.Sqrt(2);

    private sealed class Mapping : IDisposable
    {
        private readonly MemoryMappedFile file;
        private readonly MemoryMappedViewAccessor view;
        private readonly byte* handle;
        public readonly byte* Pointer;

        public Mapping(string path, long bytes, bool create)
        {
            if (create)
                using (var stream = new FileStream(path, FileMode.Create, FileAccess.Write))
                    stream.SetLength(bytes);
            file = MemoryMappedFile.CreateFromFile(path, FileMode.Open, null, bytes, MemoryMappedFileAccess.ReadWrite);
            view = file.CreateViewAccessor();
            byte* pointer = null;
            view.SafeMemoryMappedViewHandle.AcquirePointer(ref pointer);
            handle = pointer;
            Pointer = handle + view.PointerOffset;
        }

        public void Dispose()
        {
            view.SafeMemoryMappedViewHandle.ReleasePointer();
            view.Dispose();
            file.Dispose();
        }
    }

    private sealed class Heap
    {
        private long[] values = new long[65536];
        private int size;
        public int Count { get { return size; } }

        public void Push(long value)
        {
            if (size == values.Length)
                Array.Resize(ref values, checked(size * 2));
            int i = size++;
            while (i > 0)
            {
                int parent = (i - 1) / 2;
                if (values[parent] <= value) break;
                values[i] = values[parent];
                i = parent;
            }
            values[i] = value;
        }

        public long Pop()
        {
            long result = values[0], last = values[--size];
            int i = 0;
            while (i * 2 + 1 < size)
            {
                int child = i * 2 + 1;
                if (child + 1 < size && values[child + 1] < values[child]) child++;
                if (last <= values[child]) break;
                values[i] = values[child];
                i = child;
            }
            values[i] = last;
            return result;
        }
    }

    private static long Key(short height, uint index)
    {
        return ((long)(height - short.MinValue) << 32) | index;
    }

    private static bool Border(short* elevation, long index, int row, int col, int width, int height)
    {
        if (row == 0 || row == height - 1 || col == 0 || col == width - 1) return true;
        for (int dir = 0; dir < 8; dir++)
            if (elevation[index + Dy[dir] * width + Dx[dir]] == Missing) return true;
        return false;
    }

    private static void Calculate(string folder, int width, int height)
    {
        long n = (long)width * height;
        if (n >= uint.MaxValue) throw new ArgumentException("Native extent exceeds the 32-bit unsigned index.");
        using (var dem = new Mapping(Path.Combine(folder, "elevation.i16"), 2L * n, false))
        using (var links = new Mapping(Path.Combine(folder, "parent.i32"), 4L * n, true))
        using (var traversal = new Mapping(Path.Combine(folder, "order.i32"), 4L * n, true))
        using (var totals = new Mapping(Path.Combine(folder, "counts.i32"), 4L * n, true))
        {
            short* elevations = (short*)dem.Pointer;
            uint* parents = (uint*)links.Pointer;
            uint* order = (uint*)traversal.Pointer;
            uint* counts = (uint*)totals.Pointer;
            var heap = new Heap();
            uint valid = 0;
            uint i = 0;
            for (int row = 0; row < height; row++)
                for (int col = 0; col < width; col++, i++)
                    if (elevations[i] != Missing)
                    {
                        valid++;
                        if (Border(elevations, i, row, col, width, height))
                        {
                            parents[i] = uint.MaxValue;
                            heap.Push(Key(elevations[i], i));
                        }
                    }

            uint visited = 0;
            while (heap.Count > 0)
            {
                i = (uint)(heap.Pop() & 0xffffffff);
                order[visited++] = i;
                int row = (int)(i / (uint)width), col = (int)(i % (uint)width);
                short level = elevations[i];
                for (int dir = 0; dir < 8; dir++)
                {
                    int r = row + Dy[dir], c = col + Dx[dir];
                    if ((uint)r >= (uint)height || (uint)c >= (uint)width) continue;
                    uint neighbor = (uint)r * (uint)width + (uint)c;
                    if (parents[neighbor] != 0 || elevations[neighbor] == Missing) continue;
                    parents[neighbor] = i + 1;
                    if (elevations[neighbor] < level) elevations[neighbor] = level;
                    heap.Push(Key(elevations[neighbor], neighbor));
                }
            }
            if (visited != valid) throw new InvalidDataException("Priority flood did not visit every valid cell.");

            long basinBalance = 0;
            for (uint ordinal = visited; ordinal > 0;)
            {
                i = order[--ordinal];
                uint p = parents[i];
                if (p == uint.MaxValue)
                {
                    basinBalance += (long)counts[i] + 1;
                    continue;
                }
                uint next = p - 1;
                float maximum = 0;
                for (int dir = 0; dir < 8; dir++)
                {
                    uint neighbor = (uint)((long)i + Dy[dir] * width + Dx[dir]);
                    int drop = elevations[i] - elevations[neighbor];
                    float slope = dir % 2 == 0 ? drop : (float)(drop / Diagonal);
                    if (slope > maximum)
                    {
                        maximum = slope;
                        next = neighbor;
                    }
                }
                counts[next] = checked(counts[next] + counts[i] + 1);
            }
            if (basinBalance != valid) throw new InvalidDataException("The outlet count does not balance.");

            using (var reader = new BinaryReader(File.OpenRead(Path.Combine(folder, "targets.i32"))))
            using (var writer = new BinaryWriter(File.Create(Path.Combine(folder, "sampled.i32"))))
                while (reader.BaseStream.Position < reader.BaseStream.Length)
                {
                    uint target = reader.ReadUInt32();
                    writer.Write(target < n && elevations[target] != Missing ? counts[target] : uint.MaxValue);
                }
            Console.WriteLine("valid=" + valid + " routed=" + basinBalance);
        }
    }

    public static int Main(string[] args)
    {
        try
        {
            if (args.Length != 3) throw new ArgumentException("D8Disk <folder> <width> <height>");
            Calculate(args[0], int.Parse(args[1]), int.Parse(args[2]));
            return 0;
        }
        catch (Exception error)
        {
            Console.Error.WriteLine(error);
            return 1;
        }
    }
}
