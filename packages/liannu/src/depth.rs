//! 括号深度预扫描:轻量词法状态机,在解析前拦截深嵌套。
//!
//! 逐字对应 Python 版 `liannu.depth` 的语义:跳过单引号字符串('' 转义)、
//! 双引号标识符、PG Dollar 引用($tag$…$tag$)、行注释 -- 与可嵌套块注释
//! /* */,只对结构括号计数;未闭合 token 终止扫描并返回当前最大深度。

/// 跳过引号字符串/标识符,返回结束引号下标;未闭合返回末尾。
fn skip_quoted(chars: &[char], i: usize, quote: char) -> usize {
    let n = chars.len();
    let mut j = i + 1;
    while j < n {
        if chars[j] == quote {
            if j + 1 < n && chars[j + 1] == quote {
                j += 2;
                continue;
            }
            return j;
        }
        j += 1;
    }
    n
}

/// 跳过 Dollar 引用,返回结束 tag 末字符下标;未闭合返回 None。
/// 无有效 tag 时原样返回 i,交由主循环按普通字符单步处理。
fn skip_dollar_quote(chars: &[char], i: usize) -> Option<usize> {
    let n = chars.len();
    let mut j = i + 1;
    while j < n && (chars[j].is_alphanumeric() || chars[j] == '_') {
        j += 1;
    }
    // tag 首字符禁数字:$1 是函数参数占位符,不是 dollar quote
    let valid_tag = j < n && chars[j] == '$' && (j == i + 1 || !chars[i + 1].is_numeric());
    if !valid_tag {
        return Some(i);
    }
    // 按字符窗口搜索(非 ASCII tag 时字节下标与字符下标不互换)
    let tag: &[char] = &chars[i..=j];
    let hay = &chars[(j + 1).min(n)..];
    let pos = hay.windows(tag.len()).position(|w| w == tag);
    pos.map(|p| j + 1 + p + tag.len() - 1)
}

/// 跳过 -- 行注释,返回换行符下标;无换行返回 None。
fn skip_line_comment(chars: &[char], i: usize) -> Option<usize> {
    chars[i..].iter().position(|&c| c == '\n').map(|p| i + p)
}

/// 跳过可嵌套的 /* */ 块注释(PG 语义),返回闭合后的最后一个字符下标;
/// 未闭合返回末尾下标。
fn skip_block_comment(chars: &[char], i: usize) -> usize {
    let n = chars.len();
    let mut nest = 1usize;
    let mut j = i + 2;
    while j < n && nest > 0 {
        let two: [char; 2] = [chars[j], chars.get(j + 1).copied().unwrap_or('\0')];
        if two == ['/', '*'] {
            nest += 1;
            j += 2;
        } else if two == ['*', '/'] {
            nest -= 1;
            j += 2;
        } else {
            j += 1;
        }
    }
    j.saturating_sub(1)
}

/// 跳过引号/注释/Dollar 引用,返回 token 末字符下标;未闭合返回 None。
/// 普通字符原样返回 i,由主循环按单字符步进。
fn skip_nonparen_token(chars: &[char], i: usize) -> Option<usize> {
    match chars[i] {
        '\'' | '"' => Some(skip_quoted(chars, i, chars[i])),
        '$' => skip_dollar_quote(chars, i),
        '-' if i + 1 < chars.len() && chars[i + 1] == '-' => skip_line_comment(chars, i),
        '/' if i + 1 < chars.len() && chars[i + 1] == '*' => Some(skip_block_comment(chars, i)),
        _ => Some(i),
    }
}

/// 空段扫描:引号/注释感知地按 `;` 分段,丢掉末尾空段后仍存在空段
/// 即内置 statements 含 None 的形态(内置仅容许一个末尾分号)。
pub fn has_internal_empty_segment(sql: &str) -> bool {
    let chars: Vec<char> = sql.chars().collect();
    let n = chars.len();
    let mut segments: Vec<bool> = Vec::new();
    let mut cur_has_content = false;
    let mut i = 0;
    while i < n {
        match chars[i] {
            '\'' | '"' => {
                cur_has_content = true;
                i = skip_quoted(&chars, i, chars[i]) + 1;
            }
            '$' => {
                cur_has_content = true;
                // 无 tag / 未闭合按普通字符单步,交由解析器给出语法错误
                i = skip_dollar_quote(&chars, i).map_or(i + 1, |end| {
                    if end > i {
                        end + 1
                    } else {
                        i + 1
                    }
                });
            }
            '-' if i + 1 < n && chars[i + 1] == '-' => {
                match chars[i..].iter().position(|&c| c == '\n') {
                    Some(p) => i += p,
                    None => i = n,
                }
            }
            '/' if i + 1 < n && chars[i + 1] == '*' => i = skip_block_comment(&chars, i) + 1,
            ';' => {
                segments.push(cur_has_content);
                cur_has_content = false;
                i += 1;
            }
            c if !c.is_whitespace() => {
                cur_has_content = true;
                i += 1;
            }
            _ => i += 1,
        }
    }
    segments.push(cur_has_content);
    // 仅容许一个末尾分号:末尾空段至多弹出一个,再多的空段即内部空段形态
    if segments.len() > 1 && !*segments.last().unwrap() {
        segments.pop();
    }
    segments.iter().any(|has| !*has)
}

/// 返回圆括号最大嵌套深度(不计引号内/注释内括号)。
pub fn max_paren_depth(sql: &str) -> usize {
    let chars: Vec<char> = sql.chars().collect();
    let n = chars.len();
    let mut depth: usize = 0;
    let mut max_depth: usize = 0;
    let mut i = 0;
    while i < n {
        match chars[i] {
            '(' => {
                depth += 1;
                max_depth = max_depth.max(depth);
                i += 1;
            }
            ')' => {
                depth = depth.saturating_sub(1);
                i += 1;
            }
            _ => match skip_nonparen_token(&chars, i) {
                Some(end) => i = end + 1,
                None => return max_depth,
            },
        }
    }
    max_depth
}

#[cfg(test)]
mod tests {
    use super::max_paren_depth;

    #[test]
    fn basic_counts_structural_parens() {
        assert_eq!(max_paren_depth("SELECT 1"), 0);
        assert_eq!(max_paren_depth("SELECT abs(1)"), 1);
        assert_eq!(
            max_paren_depth("SELECT * FROM (SELECT abs(1) FROM (SELECT 1) t) s"),
            2
        );
    }

    #[test]
    fn skips_strings_comments_and_dollar_quotes() {
        // 引号内的括号不是结构括号
        assert_eq!(max_paren_depth("SELECT '(' FROM t"), 0);
        assert_eq!(max_paren_depth("SELECT ')(' FROM t"), 0);
        assert_eq!(max_paren_depth("SELECT \"(\" FROM t"), 0);
        assert_eq!(max_paren_depth("SELECT 'it''s (nested' FROM t"), 0);
        // 注释内的括号不算
        assert_eq!(max_paren_depth("SELECT 1 -- ( ( (\n, /* (( */ FROM t"), 0);
        // 嵌套块注释正确配对后才恢复计数
        assert_eq!(max_paren_depth("SELECT 1 /* /* ( */ ( */ + (2)"), 1);
        // dollar 引用内的括号不算
        assert_eq!(max_paren_depth("SELECT $fn$ ( ( ( $fn$ FROM t"), 0);
        // $1(非 dollar quote)不吞后续括号
        assert_eq!(max_paren_depth("SELECT f($1, (2)) FROM t"), 2);
        // $1$ 的 tag 以 digit 开头,PG 词法非 dollar quote
        assert_eq!(max_paren_depth("SELECT f($1$, (3)) FROM t"), 2);
    }

    #[test]
    fn unclosed_tokens_stop_scan_with_current_max() {
        // 未闭合字符串:不再有可判定的括号语义,返回已计深度
        assert_eq!(max_paren_depth("SELECT '(' FROM (t"), 1);
        assert_eq!(max_paren_depth("SELECT 1 /* ( ( ("), 0);
        assert_eq!(max_paren_depth("SELECT $fn$ ( ( ("), 0);
    }

    #[test]
    fn paren_after_comment_is_counted() {
        // 注释闭合后的第一个字符不被跳过(括号紧跟注释的场景)
        assert_eq!(max_paren_depth("SELECT 1 /*c*/) + (2"), 1);
    }

    #[test]
    fn deep_nesting_reports_exceeding_depth() {
        let sql = format!(
            "{}{}",
            "FROM (".repeat(40),
            "t".to_string() + &")".repeat(40)
        );
        assert_eq!(max_paren_depth(&sql), 40);
    }
}
