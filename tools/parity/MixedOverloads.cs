namespace XZControl
{
    public sealed partial class ScaleLeft
    {
        public int Spread(int a, int b=7) => a+b;
        public int Spread(string s, int n, params int[] tail) => 100+tail.Length;
        public int Spread(int a,int b,int c) => 3;
        public int Spread(int a,int b,int c,int d) => 4;
        public int Spread(int a,int b,int c,int d,int e) => 5;
        public int Spread(int a,int b,int c,int d,int e,int f) => 6;
        public int Spread(int a,int b,int c,int d,int e,int f,int g) => 7;
        public int Spread(int a,int b,int c,int d,int e,int f,int g,int h) => 8;
    }
}
