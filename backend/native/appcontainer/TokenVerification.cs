// LPAC 的独立令牌检查。部分 Windows 版本不实现信息类 46；查询内核令牌上的
// WIN://NOALLAPPPKG UInt64 属性，不以“请求了 LPAC”代替“实际得到 LPAC”。
// 结构布局参见 phnt/ntseapi.h；属性语义参见 Google Project Zero NtCoreLib/NtToken.cs。
using System;
using System.ComponentModel;
using System.Runtime.InteropServices;

internal static class TokenVerification {
    [StructLayout(LayoutKind.Sequential)] private struct UnicodeName {
        public ushort Length, Maximum; public IntPtr Buffer;
    }
    [StructLayout(LayoutKind.Sequential)] private struct Attribute {
        public UnicodeName Name; public ushort Type, Reserved;
        public uint Flags, Count; public IntPtr Values;
    }
    [StructLayout(LayoutKind.Sequential)] private struct Information {
        public ushort Version, Reserved; public uint Count; public IntPtr Attributes;
    }
    private static void Bounds(IntPtr p, long bytes, IntPtr start, int size) {
        long offset = p.ToInt64() - start.ToInt64();
        if (offset < 0 || bytes < 0 || offset > size - bytes) throw new InvalidOperationException();
    }
    internal static bool IsLpac(IntPtr token) {
        int value, returned;
        if (Win32.GetTokenInformation(token, 46, out value, 4, out returned)) return value != 0;
        if (Marshal.GetLastWin32Error() != 87) throw new Win32Exception(Marshal.GetLastWin32Error());
        int status = Win32.QueryTokenBuffer(token, 39, IntPtr.Zero, 0, out returned);
        if (status != unchecked((int)0xC0000023) || returned < 16 || returned > 65536)
            throw new Win32Exception(status);
        IntPtr buffer = Marshal.AllocHGlobal(returned); int size = returned;
        try {
            status = Win32.QueryTokenBuffer(token, 39, buffer, size, out returned);
            if (status < 0) throw new Win32Exception(status);
            var info = (Information)Marshal.PtrToStructure(buffer, typeof(Information));
            if (info.Version != 1 || info.Count > 256) throw new InvalidOperationException();
            int stride = Marshal.SizeOf(typeof(Attribute));
            Bounds(info.Attributes, info.Count * stride, buffer, size);
            for (int i = 0; i < info.Count; i++) {
                var item = (Attribute)Marshal.PtrToStructure(IntPtr.Add(info.Attributes, i * stride), typeof(Attribute));
                Bounds(item.Name.Buffer, item.Name.Length, buffer, size);
                string name = Marshal.PtrToStringUni(item.Name.Buffer, item.Name.Length / 2);
                if (name != "WIN://NOALLAPPPKG") continue;
                if (item.Type != 2 || item.Count != 1 || (item.Flags & 0x10) != 0) return false;
                Bounds(item.Values, 8, buffer, size);
                return Marshal.ReadInt64(item.Values) != 0;
            }
            return false;
        } finally { Marshal.FreeHGlobal(buffer); }
    }
}
