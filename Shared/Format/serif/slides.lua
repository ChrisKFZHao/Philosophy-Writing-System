-- Serif template, slides: a Pandoc Lua filter used for both the PDF (HTML) and pptx output.
-- Modelled on the author's own deck:
--   * a quotation is a bullet item like any other, not an indented block: a quotation
--     under an item becomes a second-level bullet, a quotation on its own a first-level one;
--   * the quotation keeps its quotation marks and the citation that follows it.
-- For HTML, each slide's content after the heading is wrapped in <div class="body">, the
-- body placeholder that slides.css positions and slides.js shrinks to fit.

local function is_html()
  return FORMAT:match("html") ~= nil
end

local function quote_item(block)
  if block.t == "Para" or block.t == "Plain" then
    return pandoc.Plain({ pandoc.Span(block.content, { class = "quote" }) })
  end
  return block
end

-- [formula]{.nowrap} is kept on one line by CSS in HTML; pptx has no such style, so its
-- spaces become no-break spaces there.
function Span(span)
  if is_html() or not span.classes:includes("nowrap") then
    return nil
  end
  return pandoc.walk_inline(span, {
    Space = function()
      return pandoc.Str("\u{00A0}")
    end,
  })
end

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
