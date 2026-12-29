using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Runtime.InteropServices;
using System.Web.Script.Serialization;

namespace FormLab {
    internal sealed class Ledger : IDisposable {
        const string Dll="winsqlite3.dll";
        [DllImport(Dll,CallingConvention=CallingConvention.Cdecl,CharSet=CharSet.Unicode,ExactSpelling=true)] static extern int sqlite3_open16(string file,out IntPtr db);
        [DllImport(Dll,CallingConvention=CallingConvention.Cdecl)] static extern int sqlite3_close(IntPtr db);
        [DllImport(Dll,CallingConvention=CallingConvention.Cdecl)] static extern IntPtr sqlite3_errmsg16(IntPtr db);
        [DllImport(Dll,CallingConvention=CallingConvention.Cdecl,CharSet=CharSet.Unicode,ExactSpelling=true)] static extern int sqlite3_prepare16_v2(IntPtr db,string sql,int len,out IntPtr statement,IntPtr tail);
        [DllImport(Dll,CallingConvention=CallingConvention.Cdecl,CharSet=CharSet.Unicode,ExactSpelling=true)] static extern int sqlite3_bind_text16(IntPtr s,int index,string text,int bytes,IntPtr destructor);
        [DllImport(Dll,CallingConvention=CallingConvention.Cdecl)] static extern int sqlite3_column_count(IntPtr s);
        [DllImport(Dll,CallingConvention=CallingConvention.Cdecl)] static extern IntPtr sqlite3_column_text16(IntPtr s,int i);
        [DllImport(Dll,CallingConvention=CallingConvention.Cdecl)] static extern int sqlite3_step(IntPtr s);
        [DllImport(Dll,CallingConvention=CallingConvention.Cdecl)] static extern int sqlite3_finalize(IntPtr s);
        [DllImport(Dll,CallingConvention=CallingConvention.Cdecl)] static extern int sqlite3_busy_timeout(IntPtr db,int ms);
        IntPtr db;
        public static string Stamp {get{return DateTime.Now.ToString("yyyy-MM-dd HH:mm:ss.fff");}}
        public static string Json(object value) {return new JavaScriptSerializer().Serialize(value);}
        public static Dictionary<string,string> Parse(string value) {return new JavaScriptSerializer().Deserialize<Dictionary<string,string>>(value);}
        void Check(int status) {
            if(status!=0) throw new IOException("账本操作失败 · "+(db==IntPtr.Zero?"无法打开数据库":Marshal.PtrToStringUni(sqlite3_errmsg16(db))));
        }
        public Ledger(string dir) {
            Check(sqlite3_open16(Path.Combine(dir,"lab.db"),out db));
            Check(sqlite3_busy_timeout(db,1800));
            Query("CREATE TABLE IF NOT EXISTS runs(id TEXT PRIMARY KEY,stamp TEXT,name TEXT,scene TEXT,template TEXT,expected TEXT)");
            Query("CREATE TABLE IF NOT EXISTS attempts(run TEXT,stamp TEXT,status TEXT,reason TEXT,payload TEXT)");
            Query("CREATE TABLE IF NOT EXISTS orders(run TEXT,business TEXT,payload TEXT,PRIMARY KEY(run,business))");
            Query("CREATE TABLE IF NOT EXISTS notes(run TEXT,stamp TEXT,bridgeId TEXT,result TEXT)");
            Query("CREATE TABLE IF NOT EXISTS snapshots(run TEXT,stamp TEXT,payload TEXT)");
            Query("CREATE TABLE IF NOT EXISTS flow_events(run TEXT,stamp TEXT,action TEXT,payload TEXT)");
        }
        public void Dispose(){if(db!=IntPtr.Zero){sqlite3_close(db);db=IntPtr.Zero;}}
        public List<string[]> Query(string sql,params string[] args) {
            IntPtr st;
            Check(sqlite3_prepare16_v2(db,sql,-1,out st,IntPtr.Zero));
            try {
                for(int i=0;i<args.Length;i++) Check(sqlite3_bind_text16(st,i+1,args[i]??"",-1,new IntPtr(-1)));
                var results=new List<string[]>();
                int rc;
                while((rc=sqlite3_step(st))==100) {
                    var row=new string[sqlite3_column_count(st)];
                    for(int i=0;i<row.Length;i++) row[i]=Marshal.PtrToStringUni(sqlite3_column_text16(st,i))??"";
                    results.Add(row);
                }
                if(rc!=101) Check(rc);
                return results;
            } finally {sqlite3_finalize(st);}
        }
        public string Start(Template t,string scene,string expected) {
            string id=Guid.NewGuid().ToString("N").Substring(0,12).ToUpperInvariant();
            Query("INSERT INTO runs VALUES(?,?,?,?,?,?)",id,Stamp,t.name,scene,Json(t),expected);
            return id;
        }
        public void Attempt(string run,string status,string reason,Dictionary<string,string> raw) {
            Query("INSERT INTO attempts VALUES(?,?,?,?,?)",run,Stamp,status,reason,Json(raw));
        }
        public bool Post(string run,string key,Dictionary<string,string> raw,Dictionary<string,string> normalized) {
            Query("BEGIN IMMEDIATE");
            try {
                bool fresh=Query("SELECT 1 FROM orders WHERE run=? AND business=?",run,key).Count==0;
                if(fresh) Query("INSERT INTO orders VALUES(?,?,?)",run,key,Json(normalized));
                Attempt(run,fresh?"已保存":"重复拦截",key,raw);
                Query("COMMIT");
                return fresh;
            } catch {Query("ROLLBACK");throw;}
        }
        public string Export(string run) {
            return Json(new {
                test=run, runColumns=new[]{"time","name","scenario","template","expected"},
                run=Query("SELECT stamp,name,scene,template,expected FROM runs WHERE id=?",run),
                attempts=Query("SELECT stamp,status,reason,payload FROM attempts WHERE run=? ORDER BY rowid",run)
                    .Select(a=>new{time=a[0],status=a[1],reason=a[2],controls=Parse(a[3])}).ToArray(),
                saved=Query("SELECT business,payload FROM orders WHERE run=? ORDER BY rowid",run)
                    .Select(o=>new{number=o[0],values=Parse(o[1])}).ToArray(),
                snapshots=Query("SELECT stamp,payload FROM snapshots WHERE run=? ORDER BY rowid",run)
                    .Select(s=>new{time=s[0],values=Parse(s[1])}).ToArray(),
                events=Query("SELECT stamp,action,payload FROM flow_events WHERE run=? ORDER BY rowid",run)
                    .Select(s=>new{time=s[0],action=s[1],values=Parse(s[2])}).ToArray(),
                observations=Query("SELECT stamp,bridgeId,result FROM notes WHERE run=? ORDER BY rowid",run)
                    .Select(n=>new{time=n[0],bridgeRunId=n[1],reported=n[2]}).ToArray()
            });
        }
    }
}
