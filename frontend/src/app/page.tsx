import { Suspense } from "react";
import { CompanyRadar } from "@/components/CompanyRadar";
import { JobsList } from "@/components/JobsList";
import { Loading } from "@/components/ui";

export default function Home() {
  return (
    <div className="space-y-8">
      <Suspense fallback={<Loading />}>
        <JobsList />
      </Suspense>
      <CompanyRadar />
    </div>
  );
}
