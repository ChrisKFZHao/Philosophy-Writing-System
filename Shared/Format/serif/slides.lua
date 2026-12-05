-- Serif template, slides: a Pandoc Lua filter used for both the PDF (HTML) and pptx output.
-- Modelled on the author's own deck:
--   * a quotation is a bullet item like any other, not an indented block: a quotation
--     under an item becomes a second-level bullet, a quotation on its own a first-level one;
--   * the quotation keeps its quotation marks and the citation that follows it.
-- For HTML, each slide's content after the heading is wrapped in <div class="body">, the
-- body placeholder that slides.css positions and slides.js shrinks to fit.
-- Line breaks, in both outputs: a parenthetical citation such as "(Dretske, 1977, p. 252)"
-- and a page range such as "248–268" are never split across lines.

local NBSP = "\u{00A0}"
local WJ = "\u{2060}" -- word joiner: forbids a line break, takes no space

local function is_html()
  return FORMAT:match("html") ~= nil
end

local function quote_item(block)
  if block.t == "Para" or block.t == "Plain" then
    return pandoc.Plain({ pandoc.Span(block.content, { class = "quote" }) })
  end
  return block
end

-- No break on either side of the en dash of a numeric range.
local function join_range(text)
  return (text:gsub("(%d)–(%d)", "%1" .. WJ .. "–" .. WJ .. "%2"))
end

function Str(str)
  local text = join_range(str.text)
  if text ~= str.text then
    return pandoc.Str(text)
  end
  return nil
end

-- [formula]{.nowrap} is kept on one line by CSS in HTML; pptx has no such style, so its
-- spaces become no-break spaces there and ")(" is glued with a word joiner.
function Span(span)
  if is_html() or not span.classes:includes("nowrap") then
    return nil
  end
  return pandoc.walk_inline(span, {
    Space = function()
      return pandoc.Str(NBSP)
    end,
    Str = function(str)
      return pandoc.Str((str.text:gsub("%)%(", ")" .. WJ .. "(")))
    end,
  })
end

-- If a parenthetical citation starts at inlines[start], return the index of its last Str.
-- A citation opens with "(" or "（", closes within a few words, and contains a year;
-- a single Str such as "(1977)." is already unbreakable and is skipped.
local function citation_end(inlines, start)
  local first = inlines[start]
  if first.t ~= "Str" then
    return nil
  end
  local text = first.text
  if not (text:sub(1, 1) == "(" or text:sub(1, 3) == "（") then
    return nil
  end
  if text:find(")", 1, true) or text:find("）", 1, true) then
    return nil
  end
  for i = start + 1, math.min(#inlines, start + 8) do
    local el = inlines[i]
    if el.t == "Str" then
      text = text .. " " .. el.text
      if el.text:find(")", 1, true) or el.text:find("）", 1, true) then
        return text:match("%d%d%d%d") and i or nil
      end
    elseif el.t ~= "Space" then
      return nil
    end
  end
  return nil
end

function Inlines(inlines)
  local out = pandoc.Inlines({})
  local i = 1
  while i <= #inlines do
    local last = citation_end(inlines, i)
    if last then
      for j = i, last do
        out:insert(inlines[j].t == "Space" and pandoc.Str(NBSP) or inlines[j])
      end
      i = last + 1
    else
      out:insert(inlines[i])
      i = i + 1
    end
  end
  return out
end

-- pptx has no orphan control, so the last four visible characters of a paragraph are
-- glued with word joiners (a space among them becomes a no-break space); the last line
-- then holds at least four. A paragraph whose tail is a Latin word is left alone, since
-- a word cannot break anyway. (In HTML, slides.js does this by measuring the lines.)
local TAIL = 4

local function codes_of(text)
  local codes = {}
  for _, code in utf8.codes(text) do
    table.insert(codes, code)
  end
  return codes
end

local function glue_tail(block)
  if is_html() then
    return nil
  end
  local content = block.content
  local last = content[#content]
  if not last or last.t ~= "Str" then
    return nil
  end
  local last_codes = codes_of(last.text)
  if last_codes[#last_codes] < 0x2000 then
    return nil
  end
  local need = TAIL
  local k = #content
  while k >= 1 and need > 0 do
    local el = content[k]
    if el.t == "Str" then
      local codes = codes_of(el.text)
      local take = math.min(need, #codes)
      need = need - take
      local out = {}
      for i, code in ipairs(codes) do
        local first_taken = #codes - take + 1
        if i > first_taken or (i == first_taken and need > 0 and k > 1) then
          table.insert(out, WJ)
        end
        table.insert(out, utf8.char(code))
      end
      content[k] = pandoc.Str(table.concat(out))
    elseif el.t == "Space" then
      content[k] = pandoc.Str(NBSP)
    elseif el.t == "Span" then
      need = need - math.min(need, utf8.len(pandoc.utils.stringify(el)) or need)
      if need > 0 and k > 1 then
        content:insert(k, pandoc.Str(WJ))
      end
    else
      break
    end
    k = k - 1
  end
  block.content = content
  return block
end

Para = glue_tail
Plain = glue_tail

function BlockQuote(quote)
  local items = {}
  for _, block in ipairs(quote.content) do
    table.insert(items, { quote_item(block) })
  end
  return pandoc.BulletList(items)
end

-- A quotation turned into a list should join the list next to it, not start a new one.
-- Lists are rebuilt rather than edited in place: element contents are copies in Lua.
function Blocks(blocks)
  local merged = pandoc.Blocks({})
  local pending = nil
  local function flush()
    if pending then
      merged:insert(pandoc.BulletList(pending))
      pending = nil
    end
  end
  for _, block in ipairs(blocks) do
    if block.t == "BulletList" then
      pending = pending or {}
      for _, item in ipairs(block.content) do
        table.insert(pending, item)
      end
    else
      flush()
      merged:insert(block)
    end
  end
  flush()
  return merged
end

function Pandoc(doc)
  if not is_html() then
    return doc
  end
  local blocks = pandoc.Blocks({})
  local group = nil
  local function flush()
    if group then
      blocks:insert(pandoc.Div(group, { class = "body" }))
      group = nil
    end
  end
  for _, block in ipairs(doc.blocks) do
    if block.t == "Header" and block.level == 1 then
      flush()
      blocks:insert(block)
      group = pandoc.Blocks({})
    elseif group then
      group:insert(block)
    else
      blocks:insert(block)
    end
  end
  flush()
  doc.blocks = blocks
  return doc
end
