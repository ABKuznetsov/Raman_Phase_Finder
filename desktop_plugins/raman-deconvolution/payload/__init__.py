"""Raman Phase Finder sidebar. Numerical imports are deferred until execution."""
from uuid import uuid4

from vibrational_finder.interface_model.language import current_language
from vibrational_finder.plugin_api.artifacts import SpectrumResult, TableColumn, TableResult
from vibrational_finder.plugin_api.background import SpectrumView, ParameterSpec
from vibrational_finder.plugin_api.ui import (
    ActionAvailability, ActionBinding, ActionDescriptor, ActionResult, ChoiceParameter,
    ColorRGB, PanelDescriptor, PlotLabel, PlotCurve, PlotLayerData, PlotLayerDescriptor,
    PlotRowPoint, ShowPanelTable, ShowPlotLayer, TextParameter,
)
from vibrational_finder.plugins import Contribution, Plugin

ID = "raman-deconvolution"
PANEL, RUN, LAYER = (ID+"."+s for s in ("panel","fit","layer"))
RU = current_language()=="ru"


def t(en, ru):
    return ru if RU else en


TITLE = t("Deconvolution","Деконволюция")
FIT = t("Fit spectrum","Разложить спектр")
MODEL = t("Fit","Сумма")
BASE = t("Baseline","Фон")
RES = t("Residual","Остаток")
COLUMNS = ("№",t("Centre","Центр"),t("Height","Высота"),"FWHM",t("Area","Площадь"),"%","η",t("Group","Группа"))
COLORS = ((34,114,198),(204,88,10),(0,138,112),(125,73,170),(185,45,92),(107,130,19))


def choice(key, label, *options):
    return ChoiceParameter(key,label,options,options[0])


FIELDS = (
    choice("source",t("Start from","Исходные полосы"),t("Maxima","Максимумы"),t("With shoulders","С плечами"),t("Phase fit","Из фазовой деконволюции")),
    choice("profile",t("Profile","Профиль"),t("Pseudo-Voigt","Псевдо-Фойгт"),t("Gaussian","Гаусс"),t("Lorentzian","Лоренц")),
    choice("baseline",BASE,t("Linear","Линейный"),t("Quadratic","Квадратичный"),t("Constant","Постоянный"),t("None","Без фона")),
    ParameterSpec("lower",t("From, cm⁻¹","От, см⁻¹"),"number",0.,-100000.,100000.,1.),
    ParameterSpec("upper",t("To, cm⁻¹","До, см⁻¹"),"number",0.,-100000.,100000.,1.),
    TextParameter("centres",t("Centres, cm⁻¹","Центры, см⁻¹")),
    TextParameter("groups",t("Groups","Группы")),
    TextParameter("title",t("Variant","Вариант")),
    choice("output",t("Output","Результат"),t("Preview","Просмотр"),t("Save under spectrum","Добавить к спектру")),
    ParameterSpec("limit",t("Peak limit","Макс. пиков"),"integer",8,1,16,1),
    ParameterSpec("threshold",t("Prominence, σ","Выраженность, σ"),"number",4.,1.,50.,.5),
    ParameterSpec("drift",t("Shift ±, −1 = auto","Сдвиг ±, −1 = авто"),"number",-1.,-1.,10000.,.5),
    ParameterSpec("wmin",t("Min FWHM","Мин. FWHM"),"number",0.,0.,100000.,1.),
    ParameterSpec("wmax",t("Max FWHM","Макс. FWHM"),"number",0.,0.,100000.,1.),
    choice("shared","FWHM",t("Individual","Раздельная"),t("Shared","Общая")),
    choice("loss",t("Loss","Метод"),t("Least squares","МНК"),t("Robust","Устойчивый")),
)
ERRORS = {
    "phases":t("Run standard phase fitting and allow reading its results. Select 1–16 bands.",
               "Выполните штатную деконволюцию по фазам и разрешите чтение результата. Выберите диапазон с 1–16 полосами."),
    "data":t("Invalid spectrum.","Некорректный спектр."),
    "range":t("Check interval and number of points.","Проверьте диапазон и число точек."),
    "axis":t("Repeated X values.","Повторяющиеся значения сдвига."),
    "empty":t("No peaks. Specify centres.","Пики не найдены. Задайте центры."),
    "width":t("Check FWHM bounds.","Проверьте границы FWHM."),
    "centres":t("Enter 1–16 distinct centres in range.","Укажите от 1 до 16 разных центров в диапазоне."),
    "groups":t("Use unique peak numbers. A=1,3; B=2","Укажите существующие номера без повторов. А=1,3; Б=2"),
    "convergence":t("Fit did not converge. Narrow the interval.","Нет сходимости. Сузьте диапазон."),
    "storage":t("Allow publication to the project.","Разрешите сохранение результатов в проекте."),
    "title":t("Shorten the variant name.","Сократите имя варианта до 70 знаков."),
}


def group_indices(text, count):
    groups, used = {}, set()
    for part in text.split(";"):
        if not part.strip():
            continue
        name, _, numbers = part.partition("=")
        name = name.strip()
        if not name or len(name)>48 or name in groups:
            raise ValueError("groups")
        group = []
        for number in numbers.replace(","," ").split():
            if not number.isdecimal() or not 1<=int(number)<=count or int(number) in used:
                raise ValueError("groups")
            used.add(int(number))
            group.append(int(number)-1)
        if not group:
            raise ValueError("groups")
        groups[name] = group
    return groups


def calculate(s, p, context, phase_bands):
    import numpy as np
    from .model import fit
    try:
        seeds = [float(a.replace(",",".")) for a in p["centres"].replace(";"," ").split()]
    except ValueError:
        raise ValueError("centres") from None
    if len(seeds)>16 or not np.isfinite(seeds).all():
        raise ValueError("centres")
    if len(p["title"])>70:
        raise ValueError("title")
    choices = {f.id:f.choices.index(p[f.id]) for f in FIELDS if f.kind=="choice"}
    phase_groups = {}
    if choices["source"]==2:
        bands = sorted((b for b in phase_bands if not (p["lower"] or p["upper"])
                        or p["lower"]<=b.position<=p["upper"]),key=lambda b:b.position)
        if not bands or (not seeds and len(bands)>16):
            raise ValueError("phases")
        if not seeds:
            seeds = [b.position for b in bands]
        if len(seeds)>16:
            raise ValueError("phases")
        # Only inherit an exact, unambiguous seed. User-added centres are unassigned.
        for j,c in enumerate(sorted(seeds)):
            matched = [b for b in bands if abs(c-b.position)<1e-6]
            if len(matched)==1 and matched[0].name and not matched[0].ambiguous:
                b = matched[0]
                phase_groups.setdefault(b.phase_id, (b.name[:45],[]))[1].append(j)
    result = fit(s.x,s.y,profile=choices["profile"],baseline=(1,2,0,-1)[choices["baseline"]],
                 seeds=seeds,drift=(3. if choices["source"]==2 else None) if p["drift"]<0 else p["drift"],
                 robust=bool(choices["loss"]),shared=bool(choices["shared"]),
                 shoulders=choices["source"]==1,cancelled=context.is_cancelled,
                 **{k:p[k] for k in ("lower","upper","limit","threshold","wmin","wmax")})
    groups = group_indices(p["groups"],len(result.rows))
    if not groups:
        for i,(name,indices) in enumerate(phase_groups.values(),1):
            groups[name if name not in groups else f"{name} #{i}"] = indices
    return result, groups, choices["output"]


class FitAction:
    def invoke(self, request, context):
        s, p = request.context.spectrum, request.parameters
        try:
            result, groups, save = calculate(s,p,context,request.context.phase_bands)
            if save and request.storage is None:
                raise ValueError("storage")
        except ImportError:
            return ActionResult(notices=(t("Install NumPy and SciPy.","Установите NumPy и SciPy."),))
        except ValueError as exc:
            return ActionResult(notices=(ERRORS.get(str(exc),ERRORS["data"]),))
        import numpy as np
        rows, points, labels, curves = [], [], {}, []
        x = result.x
        annotations = []
        def curve(name,y,rgb):
            stride = max(1,(len(x)+3999)//4000)
            ids = np.unique(np.r_[np.arange(0,len(x),stride),len(x)-1,np.argmax(y),np.argmin(y)])
            curves.append(PlotCurve(tuple(zip(x[ids].tolist(),y[ids].tolist())),color=ColorRGB(*rgb)))
        curve(MODEL,result.model,(18,52,74))
        curve(BASE,result.background,(115,121,133))
        y0 = float(np.min(result.model+result.residual)+.08*np.ptp(result.model+result.residual))
        curve(RES,result.residual+y0,(155,77,165))
        summary = [f"R² {result.r2:.6f}  ·  RMSE {result.rmse:.4g}",
                   t("Purple: residual shifted by ","Фиолетовый — остаток со сдвигом ")+f"{y0:+.5g}"]
        if result.limited:
            summary.append(t("Parameter at a bound","Параметр на границе"))
        sums = {}
        for j,(name,indices) in enumerate(groups.items()):
            for index in indices:
                labels[index] = (name,j)
            sums[name] = result.components[indices].sum(axis=0)
            area, percent = (sum(result.rows[i][k] for i in indices) for k in (3,4))
            summary.append(f"{name[:10]} {area:.4g} · {percent:.1f}%")
            color = COLORS[j%len(COLORS)]
            curve(name,sums[name]+result.background,color)
            top = int(np.argmax(sums[name]))
            annotations.append(PlotLabel(float(x[top]),float(result.background[top]+sums[name][top]),
                                         name,ColorRGB(*color)))
        numeric = []
        for i,row in enumerate(result.rows):
            name,j = labels.get(i,("",i+len(groups)))
            if not name or (len(groups[name])>1 and len(groups)+len(result.rows)<=21):
                color = COLORS[j%len(COLORS)]
                if name:
                    color = tuple((channel+255)//2 for channel in color)
                curve(f"#{i+1}",result.components[i]+result.background,color)
            numeric.append((i+1,*map(float,row),name))
            rows.append((str(i+1),*(f"{v:.6g}" for v in row),name))
            points.append(PlotRowPoint(float(row[0]),float(np.interp(row[0],x,result.model))))
        if save:
            title = TITLE+(" · "+p["title"] if p["title"] else f" · {x[0]:g}–{x[-1]:g}")
            meta = {**p,"tree_title":title[:100],"tree_group":uuid4().hex,
                    "rmse":result.rmse,"r2":result.r2,"limited":result.limited}
            def publish(label,payload):
                request.storage.publish(label,payload,parameters=meta,link_selected=True)
            meta.update(profile_index=next(f for f in FIELDS if f.id=="profile").choices.index(p["profile"]))
            keys = ("index","centre","height","fwhm","area","percent","eta","group")
            columns = tuple(TableColumn(k,c,"text" if k=="group" else "number") for k,c in zip(keys,COLUMNS))
            publish(t("Peak parameters","Параметры полос"),TableResult(columns,tuple(numeric)))
            for name,y in [*sums.items(),(MODEL,result.model),(BASE,result.background),(RES,result.residual)]:
                publish(name,SpectrumResult(SpectrumView(x.tolist(),y.tolist(),s.x_unit,s.y_unit)))
            summary.insert(0,t("Saved","Сохранено"))
        data = PlotLayerData(s.x_unit,s.y_unit,tuple(curves),labels=tuple(annotations))
        table = ShowPanelTable(PANEL,"\n".join(summary)[:512],COLUMNS,tuple(rows),
                               plot_layer_id=LAYER,plot_points=tuple(points))
        return ActionResult((ShowPlotLayer(LAYER,data),table))


GUIDE = t("0–0 = full range. Leave centres blank for auto or type 460 466 710. Groups by row: A=1,3; B=2. % is fitted area, not abundance.",
          "0–0 — весь спектр. Центры автоматически или через пробел (460 466 710). Группы по строкам А=1,3; Б=2. % — доля площади, не концентрация.")
PLUGIN = Plugin(ID,"0.1.1",(
    Contribution("ui.panel",PANEL,"Deconvolution",PanelDescriptor(PANEL,TITLE,(RUN,),description=GUIDE,target_id="sidebar.tab")),
    Contribution("ui.plot_layer",LAYER,"Deconvolution",PlotLayerDescriptor(LAYER,TITLE)),
    Contribution("ui.action",RUN,"Fit spectrum",ActionBinding(ActionDescriptor(
        RUN,FIT,ActionAvailability(requires_project=True,requires_spectrum=True),FIELDS,
        advanced_parameters=tuple(f.id for f in FIELDS[9:])),FitAction())),
))
