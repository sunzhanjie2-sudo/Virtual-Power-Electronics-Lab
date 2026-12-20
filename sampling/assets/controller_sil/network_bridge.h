/* Adapter between the DSP event scheduler (microseconds) and the same MNA
   integrator used by the standalone network (seconds). No second set of PWM
   edges, no prescribed bus and no efficiency multipliers in the plant. */
#define PCS_MNA_CORE
#include "network_mna.c"

static FILE *ports;
static struct {
    int bus, cap, pre, ac, line, l1, l2, cf, grid, bleed, leg[4], high[4];
    int panel[2], coil[2], boost[2], input[2], q1, q3;
    int map[GATE_COUNT], reset, battery, pre_on;
    double daylight, im[2], panel_vm[2], peak;
    unsigned long steps;
} linknet;

static int device(const char *name,int kind) {
    for(int i=0;i<np;i++)if(!strcmp(ref[i],name)) {
        if(kind==MOS ? (part[i].kind==MOS || part[i].kind==IGBT) : part[i].kind==kind)return i;
    }
    fprintf(stderr,"Missing circuit device %s. ",name);
    return -1;
}
static int read_network(void) {
    double comp;
    if(scanf("%lf",&comp)!=1 || !(comp>=0 && comp<=1.5))return 0;
    if(!read_case() || nd || ng<7 || !d.active)return 0;
    char name[32];
#define FIND(key,s,k) do{int id=device(s,k); if(id<0)return 0;linknet.key=id;}while(0)
    FIND(cap,"C_DC",C); FIND(bleed,"R_BLEED",R); FIND(pre,"D_PRE",DIODE);
    FIND(l1,"L1_L",L); FIND(l2,"L2_L",L); FIND(cf,"C_F_L",C);
    FIND(q1,"Q_H1",MOS); FIND(q3,"Q_H3",MOS); FIND(grid,"V_GRID_L",VS);
    /* Feed-forward parameter only. The network stamps and the voltage/current
       references remain unchanged. Two series devices carry each active vector. */
    const Element *q=part+linknet.q1;
    d.main.ron_comp=comp;
    d.main.switch_r=q->value;
    if(q->kind==IGBT) {
        d.main.switch_v0=q->vce;
        d.main.diode_v0=q->vf;
        d.main.diode_r=q->rd;
    }
    linknet.bus=part[linknet.cap].a;
    linknet.ac=part[linknet.l1].a;
    linknet.line=part[linknet.grid].b;
    for(int i=0;i<6;i++){
        snprintf(name,sizeof name,"Q_H%d",i+1);
        int id=device(name,MOS); if(id<0)return 0;
        linknet.map[i]=part[id].gate;
    }
    for(int j=0;j<sw.count;j++){
        snprintf(name,sizeof name,"L_BDC%d",j+1);
        FIND(leg[j],name,L);
        snprintf(name,sizeof name,"Q_BDC%dH",j+1);
        FIND(high[j],name,MOS);
        linknet.map[10+j]=part[linknet.high[j]].gate;
        snprintf(name,sizeof name,"Q_BDC%dL",j+1);
        int id=device(name,MOS);if(id<0)return 0;
        linknet.map[6+j]=part[id].gate;
    }
    for(int j=0;j<2;j++){
        snprintf(name,sizeof name,"B_STR%d",j+1); FIND(panel[j],name,PV);
        snprintf(name,sizeof name,"L_PV%d",j+1); FIND(coil[j],name,L);
        snprintf(name,sizeof name,"C_IN%d",j+1); FIND(input[j],name,C);
        snprintf(name,sizeof name,"D_PV%d",j+1); FIND(boost[j],name,DIODE);
        snprintf(name,sizeof name,"Q_PV%d",j+1);
        int id=device(name,MOS);if(id<0)return 0;
        linknet.map[14+j]=part[id].gate;
        linknet.im[j]=part[linknet.panel[j]].amp;
        linknet.panel_vm[j]=part[linknet.panel[j]].value;
    }
#undef FIND
    linknet.daylight=-1.;
    sw.network=1;
    ports=fopen("ports.bin","wb");
    return ports!=NULL;
}
static double high_current(void) {
    double a=0.;
    for(int j=0;j<sw.count;j++)a-=amp[linknet.high[j]];
    return a;
}
static double inv_current(void){return amp[linknet.q1]+amp[linknet.q3];}
static double solar_current(void){return amp[linknet.boost[0]]+amp[linknet.boost[1]];}
static int port_row(void) {
    double pre=amp[linknet.pre], ib=high_current(), ia=inv_current(), ic=amp[linknet.cap];
    double residual=pre+ib+solar_current()-ia-ic-amp[linknet.bleed];
    double row[]={ic,part[linknet.cap].state,amp[linknet.boost[0]],amp[linknet.boost[1]],pre,ib,ia,residual};
    return fwrite(row,sizeof row,1,ports)==1;
}
static int close_network(void) {
    if(fclose(ports))return 0;
    FILE *f=fopen("balance.bin","wb");
    if(!f)return 0;
    double row[]={linknet.steps,iterations,changes,retries,worst,maxstep*1.e9};
    int ok=fwrite(row,sizeof row,1,f)==1;
    return !fclose(f) && ok;
}
/* Mechanical opening of a series contact extinguishes the disconnected
   winding in this ideal-contact model. Semiconductor inhibition does not.
   A PV string starts isolated at Voc and joins on AC enable. */
static int disconnect(int index,int open) {
    Element *e=part+index;
    if(e->open==open)return 0;
    e->open=open;
    if(open && e->kind==L)e->state=e->older=0.;
    return 1;
}
static void observe_network(VirtualMCU *m,double *v){
    *v=x[linknet.bus];
    sw.terminal=x[linknet.ac]-x[linknet.line];
    d.bridge_i=amp[linknet.l1];
    d.grid_i=amp[linknet.l2];
    d.cap_v=part[linknet.cf].state;
    m->actual_i=0.;
    for(int j=0;j<sw.count;j++)m->actual_i+=(sw.amps[j]=amp[linknet.leg[j]]);
    for(int j=0;j<2;j++){
        d.voltage[j]=x[part[linknet.input[j]].a];
        d.current[j]=amp[linknet.coil[j]];
    }
}
static int network_boundary(VirtualMCU *m,const Spec *p,double t,double *v) {
    double logic[GATE_COUNT];
    gate_levels(logic);
    int changed=0;
    for(int i=0;i<GATE_COUNT;i++){
        int j=linknet.map[i];
        if(j && gate[j]!=(int)logic[i]){gate[j]=(int)logic[i];changed=1;}
    }
    if(changed)changes++;
    changed|=disconnect(linknet.pre,!linknet.pre_on);
    for(int j=0;j<sw.count;j++)changed|=disconnect(linknet.leg[j],!linknet.battery);
    changed|=disconnect(linknet.l2,!d.connected);
    if(part[linknet.grid].amp!=d.line){part[linknet.grid].amp=d.line; changed=1;}
    for(int j=0;j<2;j++){
        if(d.sun!=linknet.daylight){
            Element *e=part+linknet.panel[j];
            e->amp=linknet.im[j]*d.sun;
            e->value=linknet.panel_vm[j]*(.92+.08*d.sun);
            e->vf=e->value*d.voc_ratio;
            changed=1;
        }
        int q=linknet.coil[j];
        /* Keep the boost diode available until the current has decayed. */
        int isolated=!linknet.im[j] || (!d.gate && (part[q].open || part[q].state<=1.e-6));
        changed|=disconnect(q,isolated);
    }
    linknet.daylight=d.sun;
    if(changed){
        if(advance(t*1e-6,0.,1)<0){
            fprintf(stderr,"network edge %.12g us",t);
            return 0;
        }
        linknet.reset=1;
        observe_network(m,v);
    }
    return 1;
}
static int propagate_network(VirtualMCU *m,const Spec *p,double t,double *next,
                double *v,double *heat,double *energy,double *load,double *pv) {
    double end=*next,h=(end-t)*1.e-6;
    const double old_v=*v, old_i=m->actual_i,i1=d.bridge_i,i2=d.grid_i;
    const double vp[]={d.voltage[0],d.voltage[1]},ip[]={d.current[0],d.current[1]};
    const double cap0=amp[linknet.cap], pre0=amp[linknet.pre];
    const double dc0=high_current(),inv0=inv_current(),pv0=solar_current();
    int ok=0;
    for(int n=0;n<10;n++){
        ok=advance(end*1.e-6,h,linknet.reset || n);
        if(ok>0)break;
        retries++;end=.5*(end+t);h=(end-t)*1e-6;
        if(h<=1.e-13)break;
    }
    if(ok<=0){
        fprintf(stderr,"network step %.12g us (%d)",t,ok);
        return 0;
    }
    *next=end;
    accept(h);
    linknet.reset=0;linknet.steps++;
    observe_network(m,v);
    m->peak=fmax(m->peak,fabs(m->actual_i));
    if(m->driving && (m->actual_i>=p->trip_hi || m->actual_i<=p->trip_lo)){
        m->oc=1;
        if(m->tripped_at<0)m->tripped_at=end;
        mute_bridge(m);
    }
    if(fabs(d.bridge_i)>=d.ac_limit)dsp_fault(GRID_TRIP,end);
    d.max_bridge_i=fmax(d.max_bridge_i,fabs(d.bridge_i));
    d.max_grid_i=fmax(d.max_grid_i,fabs(d.grid_i));
    double vg=d.line*sin(2.*PI*p->grid_hz*(t*1.e-6+h*.5)+p->grid_shift*PI/180.);
    double mid1=.5*(i1+d.bridge_i),mid2=.5*(i2+d.grid_i);
    d.interval_p+=vg*mid2*h;
    d.interval_sq[0]+=h*ramp_square(i1,mid1);
    d.interval_sq[1]+=h*ramp_square(i1-i2,mid1-mid2);
    d.interval_sq[2]+=h*ramp_square(i2,mid2);
    *energy+=.5*h*(dc0*old_v+high_current()*(*v));
    *load=.5*(inv0*old_v+inv_current()*(*v));
    *pv=.5*(pv0*old_v+solar_current()*(*v));
    d.energy_pv+=h*(*pv);
    d.energy_ac+=h*(*load);
    *heat+=h*p->rpre*ramp_square(pre0,.5*(pre0+amp[linknet.pre]));
    double cap1=amp[linknet.cap];
    sw.low[CAP_I]=fmin(sw.low[CAP_I],fmin(cap0,cap1));
    sw.high[CAP_I]=fmax(sw.high[CAP_I],fmax(cap0,cap1));
    sw.low[CAP_MS]+=ramp_square(cap0,.5*(cap0+cap1))*h/DT;
    m->filtered_v=filter_ramp(m->filtered_v,old_v,*v,h,p->cutoff);
    m->filtered_i=filter_ramp(m->filtered_i,old_i,m->actual_i,h,p->i_cutoff);
    DspChannel *s=&d.adc[IINV];
    s->filtered=filter_ramp(s->filtered,i1,d.bridge_i,h,s->cutoff);
    for(int j=0;j<2;j++){
        s=&d.adc[j?IB2:IB1];
        s->filtered=filter_ramp(s->filtered,ip[j],d.current[j],h,s->cutoff);
        s=&d.adc[j?VPV2:VPV1];
        s->filtered=filter_ramp(s->filtered,vp[j],d.voltage[j],h,s->cutoff);
        d.max_pv_i=fmax(d.max_pv_i,d.current[j]);
        if(d.current[j]>=d.pv_limit)dsp_fault(PV_TRIP,end);
    }
    lowpass(&d.adc[VG],vg,h);
    lowpass(&d.adc[ILEAK],d.leak?d.leak_a:0.,h);
    return 1;
}
