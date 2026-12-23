"""Makes a .pptx with builds, written the way PowerPoint writes them (needs python-pptx)."""
import itertools

NS = ('xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" '
      'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
      'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"')
_ids = itertools.count(100)


def target(spid, para=None, bg=False):
    inner = f'<p:txEl><p:pRg st="{para}" end="{para}"/></p:txEl>' if para is not None else "<p:bg/>" if bg else ""
    return f'<p:tgtEl><p:spTgt spid="{spid}">{inner}</p:spTgt></p:tgtEl>'


def ctn(dur, extra="", delay=0):
    return f'<p:cTn id="{next(_ids)}" dur="{dur}" fill="hold"{extra}><p:stCondLst><p:cond delay="{delay}"/></p:stCondLst></p:cTn>'


def visible(tgt, shown=True, delay=0):
    return (f'<p:set><p:cBhvr>{ctn(1, delay=delay)}{tgt}<p:attrNameLst><p:attrName>style.visibility</p:attrName>'
            f'</p:attrNameLst></p:cBhvr><p:to><p:strVal val="{"visible" if shown else "hidden"}"/></p:to></p:set>')


def fx(tgt, name, dur, way="in"):
    return f'<p:animEffect transition="{way}" filter="{name}"><p:cBhvr>{ctn(dur)}{tgt}</p:cBhvr></p:animEffect>'


def anim(tgt, attr, start, end, dur):
    return (f'<p:anim calcmode="lin" valueType="num"><p:cBhvr additive="base">{ctn(dur)}{tgt}<p:attrNameLst>'
            f'<p:attrName>{attr}</p:attrName></p:attrNameLst></p:cBhvr><p:tavLst>'
            f'<p:tav tm="0"><p:val><p:strVal val="{start}"/></p:val></p:tav>'
            f'<p:tav tm="100000"><p:val><p:strVal val="{end}"/></p:val></p:tav></p:tavLst></p:anim>')


def motion(tgt, path, dur):
    return (f'<p:animMotion origin="layout" path="{path}" pathEditMode="relative"><p:cBhvr>{ctn(dur)}{tgt}'
            '<p:attrNameLst><p:attrName>ppt_x</p:attrName><p:attrName>ppt_y</p:attrName></p:attrNameLst></p:cBhvr></p:animMotion>')


def spin(tgt, degrees, dur):
    return (f'<p:animRot by="{int(degrees * 60000)}"><p:cBhvr>{ctn(dur)}{tgt}<p:attrNameLst><p:attrName>r</p:attrName>'
            '</p:attrNameLst></p:cBhvr></p:animRot>')


def grow(tgt, percent, dur):
    return (f'<p:animScale><p:cBhvr>{ctn(dur)}{tgt}</p:cBhvr><p:by x="{percent * 1000}" y="{percent * 1000}"/></p:animScale>')


def effect(preset, behaviours, node="clickEffect", delay=0, extra=""):
    return (f'<p:par><p:cTn id="{next(_ids)}" presetID="1" presetClass="{preset}" presetSubtype="0" fill="hold" '
            f'nodeType="{node}"{extra}><p:stCondLst><p:cond delay="{delay}"/></p:stCondLst>'
            f'<p:childTnLst>{behaviours}</p:childTnLst></p:cTn></p:par>')


def click(*groups, auto=False):
    """One step. groups: (start in ms, the effects that begin then)."""
    inner = "".join(f'<p:par><p:cTn id="{next(_ids)}" fill="hold"><p:stCondLst><p:cond delay="{at}"/></p:stCondLst>'
                    f'<p:childTnLst>{effects}</p:childTnLst></p:cTn></p:par>' for at, effects in groups)
    begin = '<p:cond evt="onBegin" delay="0"><p:tn val="2"/></p:cond>' if auto else ""
    return (f'<p:par><p:cTn id="{next(_ids)}" fill="hold"><p:stCondLst><p:cond delay="indefinite"/>{begin}</p:stCondLst>'
            f'<p:childTnLst>{inner}</p:childTnLst></p:cTn></p:par>')


def timing(*steps):
    return (f'<p:timing {NS}><p:tnLst><p:par><p:cTn id="1" dur="indefinite" restart="never" nodeType="tmRoot"><p:childTnLst>'
            '<p:seq concurrent="1" nextAc="seek"><p:cTn id="2" dur="indefinite" nodeType="mainSeq"><p:childTnLst>'
            f'{"".join(steps)}</p:childTnLst></p:cTn><p:prevCondLst><p:cond evt="onPrev" delay="0"><p:tgtEl><p:sldTgt/>'
            '</p:tgtEl></p:cond></p:prevCondLst><p:nextCondLst><p:cond evt="onNext" delay="0"><p:tgtEl><p:sldTgt/>'
            '</p:tgtEl></p:cond></p:nextCondLst></p:seq></p:childTnLst></p:cTn></p:par></p:tnLst></p:timing>')


def add(slide, *steps, transition=""):
    from lxml import etree

    if transition:
        slide._element.append(etree.fromstring(transition.replace("<p:transition", f"<p:transition {NS}", 1)))
    if steps:
        slide._element.append(etree.fromstring(timing(*steps)))


def build_deck(path):
    """Slide 1: every kind of build. Slide 2: a push. Slide 3: a title over a (still) shape, fading in by itself."""
    import pptx
    from pptx.dml.color import RGBColor
    from pptx.util import Inches, Pt

    deck = pptx.Presentation()
    deck.slide_width, deck.slide_height = Inches(16), Inches(9)
    blank = deck.slide_layouts[6]

    def box(slide, x, y, w, h, color, text=""):
        shape = slide.shapes.add_shape(1, Inches(x), Inches(y), Inches(w), Inches(h))
        shape.fill.solid()
        shape.fill.fore_color.rgb = RGBColor.from_string(color)
        shape.line.fill.background()
        shape.text_frame.text = text
        return shape

    one = deck.slides.add_slide(blank)
    red = box(one, 1, 1, 3, 3, "FF0000")
    blue = box(one, 5, 1, 3, 3, "0000FF")
    green = box(one, 9, 1, 3, 3, "00B000")
    text = one.shapes.add_textbox(Inches(1), Inches(5), Inches(10), Inches(3))
    text.text_frame.text = "First point"
    for line in ("Second point", "Third point"):
        text.text_frame.add_paragraph().text = line
    for para in text.text_frame.paragraphs:
        para.font.size = Pt(48)
    r, b, g, t = (target(s.shape_id) for s in (red, blue, green, text))
    points = [target(text.shape_id, n) for n in range(3)]
    add(one,
        click((0, effect("entr", visible(r) + fx(r, "fade", 400))),                            # red fades in,
              (400, effect("entr", visible(b) + anim(b, "ppt_y", "1+#ppt_h/2", "#ppt_y", 300),  # then blue flies in
                           "afterEffect"))),
        *(click((0, effect("entr", visible(p)))) for p in points),                             # the points, one by one
        click((0, effect("path", motion(g, "M 0 0 L 0 0.5 E", 300), extra=' accel="50000" decel="50000"')
               + effect("emph", spin(r, 90, 300) + grow(r, 50, 300), "withEffect"))),
        click((0, effect("exit", fx(b, "fade", 200, "out") + visible(b, False, 199)))))

    two = deck.slides.add_slide(blank)
    box(two, 0, 0, 16, 9, "FFFF00")
    add(two, transition='<p:transition spd="slow"><p:push dir="u"/></p:transition>')

    three = deck.slides.add_slide(blank)
    box(three, 2, 2, 12, 5, "00B0B0")
    title = box(three, 4, 3, 8, 3, "800080", "Title")
    own = target(title.shape_id)
    add(three, click((0, effect("entr", visible(own) + fx(own, "wipe(left)", 300), "afterEffect")), auto=True))
    deck.save(path)
    return path
