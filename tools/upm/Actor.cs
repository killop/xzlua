using System;
using XLua;

namespace Example
{
    [CSharpCallLua] public delegate Point Transform(Point p);
    [CSharpCallLua] public delegate int Evaluate(int value);
    [CSharpCallLua] public interface IView { int Value { get; } }

    [GCOptimize, LuaCallCSharp]
    public struct Point
    {
        public int X, Y, Z;
        public Point(int x, int y, int z) { X=x; Y=y; Z=z; }
    }

    internal sealed class Detail { public int Value = 22; }

    [LuaCallCSharp]
    public sealed class Actor
    {
        public int Count;
        public int Property { get; set; }
        public Point Position;
        public event Action Changed;
        public string Choose(int value) => "int";
        public string Choose(string value) => "string";
        public void Move(Point p) { Position = p; Changed?.Invoke(); }
        public int Apply(Evaluate callback) => callback(Count);
        public int Read(IView view) => view.Value;
        public int Ref(ref int value, out int other) { value += Count; other = 2; return 7; }
        public object Details() => new Detail();
    }

    public static class Exports
    {
        [CSharpCallLua] public static Type[] Callbacks => new[] { typeof(Action) };
        [ReflectionUse] public static Type[] Reflection => new[] { typeof(Detail) };
    }
}
