using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Linq;
using System.Text;
using System.Text.RegularExpressions;
using System.Web.Script.Serialization;

namespace FormLab
{
    public class Template
    {
        public string id, name, version, key = "", button;
        public List<Field> fields = new List<Field>(), columns = new List<Field>();
        public List<Row> rows = new List<Row>();
        public Dictionary<string,string> lockedValues = new Dictionary<string,string>();
    }

    public class Field
    {
        public string id, label, type, value = "", when = "", equals = "", min = "", max = "";
        public int width;
        public bool required, readOnly, disabled, hidden;
        public List<string> options = new List<string>();
    }

    public class Row
    {
        public string id;
        public Dictionary<string,string> values = new Dictionary<string,string>();
    }

    public static class Engine
    {
        static readonly CultureInfo Invariant = CultureInfo.InvariantCulture;

        static void Require(bool condition, string path, string message)
        {
            if (!condition) throw new InvalidDataException(path + "  " + message);
        }

        static void CheckId(string id, string path, HashSet<string> ids)
        {
            Require(!string.IsNullOrWhiteSpace(id) && id.Trim() == id && !id.Contains("."),
                    path, "标识不能为空、带首尾空格或包含点号");
            Require(ids.Add(id), path, "标识重复 " + id);
        }

        // Compare the exact digits too. Decimal.TryParse alone can silently round long input.
        static bool Number(string type, string value, out decimal result)
        {
            result = 0;
            bool money = type == "money";
            if (!Regex.IsMatch(value, money ? @"\A[+-]?[0-9]+(?:\.[0-9]{1,2})?\z" : @"\A[+-]?[0-9]+\z"))
                return false;
            if (!decimal.TryParse(value, NumberStyles.AllowLeadingSign | NumberStyles.AllowDecimalPoint,
                                  Invariant, out result)) return false;
            string digits = value.TrimStart('+', '-', '0');
            if (digits.Contains(".")) digits = digits.TrimEnd('0').TrimEnd('.');
            return Math.Abs(result).ToString("0.##", Invariant).TrimStart('0') == digits;
        }

        static string Problem(Field f, string value)
        {
            if (string.IsNullOrEmpty(value)) return null;
            switch (f.type)
            {
                case "int":
                case "money":
                    decimal number, limit;
                    if (!Number(f.type, value, out number))
                        return f.type == "int" ? "请输入整数" : "请输入有效金额，最多两位小数";
                    if (f.min != "" && Number(f.type, f.min, out limit) && number < limit) return "不能小于 " + f.min;
                    if (f.max != "" && Number(f.type, f.max, out limit) && number > limit) return "不能大于 " + f.max;
                    break;
                case "date":
                    DateTime date;
                    if (!DateTime.TryParseExact(value, "yyyy-MM-dd", Invariant, DateTimeStyles.None, out date))
                        return "请输入有效日期 yyyy-MM-dd";
                    break;
                case "select":
                case "radio":
                    if (!f.options.Contains(value)) return "请选择列表中的选项";
                    break;
                case "check":
                    if (value != "true" && value != "false") return "复选框值必须为 true 或 false";
                    break;
            }
            return null;
        }

        static HashSet<string> CheckFields(List<Field> fields, string area)
        {
            var ids = new HashSet<string>();
            for (int i = 0; i < fields.Count; i++)
            {
                var f = fields[i];
                string path = area + "[" + i + "]";
                Require(f != null, path, "字段不能为空");
                CheckId(f.id, path + ".id", ids);
                Require(!string.IsNullOrWhiteSpace(f.label), path + ".label", "请填写显示名");
                Require(new[] {"text","memo","int","money","date","select","check","radio"}.Contains(f.type),
                        path + ".type", "不支持的字段类型 " + f.type);
                Require(f.width >= 0, path + ".width", "宽度不能为负数");
                f.options = f.options ?? new List<string>();
                if (f.type == "select" || f.type == "radio")
                    Require(f.options.Count > 0 && !f.options.Any(string.IsNullOrWhiteSpace)
                            && f.options.Distinct().Count() == f.options.Count,
                            path + ".options", "选项不能为空或重复");
                f.min = f.min ?? "";
                f.max = f.max ?? "";
                if (f.min != "" || f.max != "")
                {
                    Require(f.type == "int" || f.type == "money", path, "范围仅适用于整数或金额");
                    decimal min = 0, max = 0;
                    Require(f.min == "" || Number(f.type, f.min, out min), path + ".min", "最小值无效");
                    Require(f.max == "" || Number(f.type, f.max, out max), path + ".max", "最大值无效");
                    Require(f.min == "" || f.max == "" || min <= max, path + ".max", "最大值不能小于最小值");
                }
                f.value = f.value ?? "";
                f.when = f.when ?? "";
                f.equals = f.equals ?? "";
                string error = Problem(f, f.value);
                Require(error == null, path + ".value", error);
            }
            return ids;
        }

        static void CheckReferences(List<Field> fields, string area, List<Field> headers)
        {
            for (int i = 0; i < fields.Count; i++)
            {
                Field f = fields[i];
                if (f.when == "") continue;
                string path = area + "[" + i + "]";
                Field parent = headers.Find(x => x.id == f.when);
                Require(parent != null && parent != f, path + ".when", "请引用其他单头字段 " + f.when);
                string error = Problem(parent, f.equals);
                Require(error == null, path + ".equals", error);
                var visited = new HashSet<Field>();
                while (parent != null && parent.when != "")
                {
                    Require(visited.Add(parent), path + ".when", "显隐条件循环引用");
                    parent = headers.Find(x => x.id == parent.when);
                }
            }
        }

        // Protected values come only from the template. The answer file is never used for input.
        public static void Protect(Template t)
        {
            var presets=t.lockedValues ?? new Dictionary<string,string>();
            var choices=t.fields.Concat(t.columns)
                .Where(f=>!f.readOnly&&!f.disabled&&!f.hidden&&f.id!=t.key&&f.when=="")
                .OrderByDescending(f=>presets.ContainsKey(f.id)).Take(2).ToArray();
            int index=0;
            foreach(var f in choices) {
                string value;
                if(presets.TryGetValue(f.id,out value))f.value=value??"";
                if(f.required && String.IsNullOrWhiteSpace(f.value) || Problem(f,f.value)!=null)
                    throw new InvalidDataException("只读场景需要有效的模板初值 · lockedValues."+f.id);
                if(index++==0)f.readOnly=true;else f.disabled=true;
                if(t.columns.Contains(f))foreach(var r in t.rows) {
                    string key=r.id+"."+f.id;
                    if(presets.TryGetValue(key,out value))r.values[f.id]=value;
                    if(r.values.TryGetValue(f.id,out value) && (Problem(f,value)!=null || f.required&&String.IsNullOrWhiteSpace(value)))
                        throw new InvalidDataException("只读场景初值无效 · lockedValues."+key);
                }
            }
        }

        public static Template Load(string path)
        {
            try
            {
                string json = File.ReadAllText(path, new UTF8Encoding(false, true));
                var t = new JavaScriptSerializer().Deserialize<Template>(json);
                Require(t != null, "$", "模板不能为空");
                Require(!string.IsNullOrWhiteSpace(t.id), "id", "请填写模板标识");
                Require(!string.IsNullOrWhiteSpace(t.name), "name", "请填写模板名称");
                Require(!string.IsNullOrWhiteSpace(t.version), "version", "请填写版本");
                Require(!string.IsNullOrWhiteSpace(t.button), "button", "请填写按钮文字");
                t.key = t.key ?? "";
                t.fields = t.fields ?? new List<Field>();
                t.columns = t.columns ?? new List<Field>();
                t.rows = t.rows ?? new List<Row>();
                CheckFields(t.fields, "fields");
                var columns = CheckFields(t.columns, "columns");
                if (t.key != "")
                {
                    Field businessKey = t.fields.Find(f => f.id == t.key);
                    Require(businessKey != null, "key", "单号须引用单头字段");
                    Require(businessKey.required && !businessKey.hidden && businessKey.when == "",
                            "key", "单号字段 " + t.key + " 必须始终可见且必填");
                }
                CheckReferences(t.fields, "fields", t.fields);
                CheckReferences(t.columns, "columns", t.fields);
                var ids = new HashSet<string>();
                for (int i = 0; i < t.rows.Count; i++)
                {
                    var row = t.rows[i];
                    string at = "rows[" + i + "]";
                    Require(row != null, at, "行不能为空");
                    CheckId(row.id, at + ".id", ids);
                    row.values = row.values ?? new Dictionary<string,string>();
                    foreach (var pair in row.values)
                    {
                        string cell = at + ".values." + pair.Key;
                        Require(columns.Contains(pair.Key), cell, "列不存在");
                        Require(pair.Value != null, cell, "请用空字符串表示空值");
                        string error = Problem(t.columns.Find(x => x.id == pair.Key), pair.Value);
                        Require(error == null, cell, error);
                    }
                }
                return t;
            }
            catch (Exception e)
            {
                throw new InvalidDataException(Path.GetFileName(path) + "  $  " + e.Message, e);
            }
        }

        static void Visit(Template t, Action<string,Field,string> action)
        {
            foreach (var f in t.fields) action(f.id, f, f.value);
            foreach (var row in t.rows)
                foreach (var col in t.columns)
                {
                    string value;
                    if (!row.values.TryGetValue(col.id, out value)) value = col.value;
                    action(row.id + "." + col.id, col, value);
                }
        }

        public static Dictionary<string,string> Initial(Template t)
        {
            var result = new Dictionary<string,string>();
            Visit(t, (key, f, value) => result[key] = f.type == "check" && value == "" ? "false" : value);
            return result;
        }

        public static bool Visible(Field f, Dictionary<string,string> values)
        {
            string current;
            return !f.hidden && (string.IsNullOrEmpty(f.when) ||
                   (values.TryGetValue(f.when, out current) && current == f.equals));
        }

        public static List<string> Validate(Template t, Dictionary<string,string> values)
        {
            var errors = new List<string>();
            Visit(t, (key, f, initial) => {
                if (!Visible(f, values)) return;
                string value;
                values.TryGetValue(key, out value);
                string problem = (f.required || key == t.key) && string.IsNullOrWhiteSpace(value)
                    ? "必填项不能为空" : Problem(f, value);
                if (problem != null) errors.Add(key + "（" + f.label + "）" + problem);
            });
            return errors;
        }

        public static Dictionary<string,string> Normalize(Template t, Dictionary<string,string> values)
        {
            var result = new Dictionary<string,string>();
            Visit(t, (key, f, initial) => {
                string value;
                if (!Visible(f, values) || !values.TryGetValue(key, out value)) return;
                decimal number;
                if ((f.type == "money" || f.type == "int") && !string.IsNullOrEmpty(value)
                    && Number(f.type, value, out number))
                    value = number.ToString(f.type == "money" ? "F2" : "0", Invariant);
                result[key] = value;
            });
            return result;
        }

        static string Display(Dictionary<string,string> values, string key)
        {
            string value;
            return values.TryGetValue(key, out value) ? new JavaScriptSerializer().Serialize(value) : "（缺失）";
        }

        public static List<string> Diff(Dictionary<string,string> expected, Dictionary<string,string> actual)
        {
            var differences = new List<string>();
            foreach (string key in expected.Keys.Union(actual.Keys).OrderBy(k => k, StringComparer.Ordinal))
            {
                string left, right;
                if (!expected.TryGetValue(key, out left) || !actual.TryGetValue(key, out right) || left != right)
                    differences.Add(key + "  预期 " + Display(expected, key) + "  实际 " + Display(actual, key));
            }
            return differences;
        }
    }
}
